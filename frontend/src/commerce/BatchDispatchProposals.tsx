import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { CommerceError, confirmedAccessDenied } from './api'
import type { DispatchProposal, DispatchProposalApi, DispatchRecovery } from './dispatchProposalApi'
import { parseDispatchBatch } from './dispatchProposalApi'
import { money } from '../components/ResultCards'
import { ProductThumbnail } from './ProductPhoto'
import { notifyOrderChanged } from './orderChanges'
import { useSuccessFeedback } from './SuccessNotice'
import { useMerchantOrders } from '../components/MerchantOrderPhotos'
import { readDispatchReceipts } from './dispatchPresentation'

export interface DispatchBatchSource { proposalIds: string[]; sessionId: string; runId: string }
const expected = (proposal: DispatchProposal) => ({ ...proposal.input, order_no: proposal.order.order_no, client_request_id: proposal.client_request_id })
export function matchesDispatchRecovery(proposal: DispatchProposal, value: DispatchRecovery) {
  return proposal.proposal_id === value.id && proposal.digest === value.digest && !!value.expected &&
    proposal.client_request_id === value.expected.client_request_id && proposal.order.order_id === value.expected.order_id && proposal.order.order_no === value.expected.order_no &&
    proposal.input.order_id === value.expected.order_id && proposal.input.carrier === value.expected.carrier && proposal.input.tracking_number === value.expected.tracking_number &&
    (proposal.status !== 'applied' || !!proposal.result && proposal.result.order_id === value.expected.order_id && proposal.result.shipment?.carrier === value.expected.carrier && proposal.result.shipment.tracking_number === value.expected.tracking_number)
}
const errorText = (cause: unknown) => cause instanceof CommerceError ? cause.message : '暂时无法确认结果，请查询并恢复原批次。'
const batchReason = (status: string, code: string | null) => status === 'unknown' ? '结果尚未确认，请查询并恢复原批次。' : code && /EXPIRED/.test(code) ? '提案已过期，请重新准备。' : code && /STATE|DISPATCHABLE|CONFLICT|STALE/.test(code) ? '订单当前不满足发货条件，请刷新订单后重新准备。' : '本笔未完成，请核对订单状态后重新准备。'

/** All writes follow one explicit review action; ambiguous writes retain only scoped mutation metadata. */
export function BatchDispatchProposals({ api, source, recovery, onForbidden, onChanged, onComplete, onOpenRecovery }: {
  api: DispatchProposalApi; source: DispatchBatchSource; recovery: Map<string, DispatchRecovery>; onForbidden: () => void; onChanged: () => void; onComplete: (source: DispatchBatchSource, proposals: DispatchProposal[]) => void; onOpenRecovery?: () => void
}) {
  const [items, setItems] = useState<DispatchProposal[]>([]), [selected, setSelected] = useState<string[]>([]), [error, setError] = useState(''), [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(0), [pending, setPending] = useState(() => [...recovery.values()].filter(value => value.batch && source.proposalIds.includes(value.id)))
  const [outcomes, setOutcomes] = useState<Record<string, { status: 'applied' | 'failed' | 'unknown'; reason: string | null }>>({})
  const [now, setNow] = useState(Date.now), [completed, setCompleted] = useState<DispatchProposal[] | null>(null)
  const reader = useRef<AbortController | null>(null), writer = useRef<AbortController | null>(null), denied = useRef(false), done = useRef(false)
  const success = useSuccessFeedback(), idsKey = JSON.stringify(source.proposalIds)
  const orderPhotos = useMerchantOrders(items.map(proposal => proposal.order.order_no))
  const fail = useCallback((cause: unknown) => {
    setError(errorText(cause))
    if (confirmedAccessDenied(cause)) {
      denied.current = true; reader.current?.abort(); writer.current?.abort(); recovery.clear()
      setPending([]); setItems([]); setSelected([]); setOutcomes({}); setCompleted(null); onForbidden()
    }
  }, [recovery, onForbidden])
  const load = useCallback(async () => {
    if (denied.current || writer.current) return
    reader.current?.abort(); const controller = new AbortController(); reader.current = controller
    setLoading(true); setError('')
    try {
      const ids = JSON.parse(idsKey) as string[]
      if (!ids.length || ids.length > 8 || new Set(ids).size !== ids.length) throw new CommerceError(0, 'invalid')
      const results = await Promise.allSettled(ids.map(id => api.get(id, controller.signal)))
      if (controller.signal.aborted) return
      const accessFailure = results.find(result => result.status === 'rejected' && confirmedAccessDenied(result.reason))
      if (accessFailure?.status === 'rejected') throw accessFailure.reason
      if (results.some(result => result.status === 'rejected')) throw new CommerceError()
      const proposals = results.flatMap(result => result.status === 'fulfilled' ? [result.value] : [])
      if (proposals.some((proposal, index) => proposal.proposal_id !== ids[index]) || new Set(proposals.map(proposal => proposal.order.order_id)).size !== proposals.length) throw new CommerceError(0, 'invalid')
      // A list refresh cannot resolve a mutation: the recovery action validates its original input first.
      setItems(proposals); setSelected(proposals.filter(proposal => proposal.status === 'pending').map(proposal => proposal.proposal_id))
    } catch (cause) { if (!controller.signal.aborted) fail(cause) }
    finally { if (!controller.signal.aborted) setLoading(false) }
  }, [api, idsKey, fail])
  useEffect(() => {
    void load()
    const timer = setInterval(() => setNow(Date.now()), 1000)
    const protect = (event: BeforeUnloadEvent) => { if (recovery.size) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('beforeunload', protect)
    return () => { reader.current?.abort(); writer.current?.abort(); clearInterval(timer); window.removeEventListener('beforeunload', protect) }
  }, [load, recovery])
  useEffect(() => {
    if (!completed) return
    const timer = setTimeout(() => onComplete(source, completed), 1000)
    return () => clearTimeout(timer)
  }, [completed, onComplete, source])

  async function execute(recover = false) {
    if (denied.current || writer.current || done.current || loading || !recover && recovery.size) return
    const values: DispatchRecovery[] = recover ? [...recovery.values()].filter(value => value.batch && source.proposalIds.includes(value.id)) : items.filter(proposal => selected.includes(proposal.proposal_id) && proposal.status === 'pending' && Date.parse(proposal.expires_at) > Date.now()).map(proposal => ({ id: proposal.proposal_id, digest: proposal.digest, action: 'confirm', expected: expected(proposal), batch: true, batchSource: source }))
    if (!values.length || values.length > 8 || !api.confirmBatch) return
    const controller = new AbortController(); writer.current = controller; reader.current?.abort()
    for (const value of values) recovery.set(value.id, value)
    setPending([...recovery.values()].filter(value => value.batch && source.proposalIds.includes(value.id))); setBusy(values.length); setLoading(false); setError('')
    const resolved = new Map<string, DispatchProposal>(), nextOutcomes: typeof outcomes = {}
    const accept = (proposal: DispatchProposal, value: DispatchRecovery) => {
      if (!matchesDispatchRecovery(proposal, value)) throw new CommerceError(0, 'invalid')
      resolved.set(proposal.proposal_id, proposal)
      recovery.delete(value.id)
      nextOutcomes[value.id] = { status: proposal.status === 'applied' ? 'applied' : 'failed', reason: proposal.status === 'applied' ? null : `提案${{ stale: '已变化', rejected: '已拒绝', expired: '已过期', pending: '仍待确认' }[proposal.status]}` }
      if (proposal.status === 'applied') notifyOrderChanged(proposal.order.order_id)
    }
    try {
      const unresolved: DispatchRecovery[] = []
      for (const value of values) {
        if (controller.signal.aborted) return
        if (recover) {
          const current = await api.get(value.id, controller.signal)
          if (controller.signal.aborted) return
          if (!matchesDispatchRecovery(current, value)) throw new CommerceError(0, 'invalid')
          if (current.status !== 'pending') { accept(current, value); continue }
        }
        unresolved.push(value)
      }
      if (unresolved.length) {
        const requested = unresolved.map(value => ({ proposal_id: value.id, digest: value.digest }))
        // Revalidate at this boundary too, so fixture/custom API implementations fail closed.
        const result = parseDispatchBatch(await api.confirmBatch(requested, controller.signal), requested)
        if (controller.signal.aborted) return
        for (let index = 0; index < result.items.length; index++) {
          const item = result.items[index], value = unresolved[index]
          if (item.proposal && !matchesDispatchRecovery(item.proposal, value)) throw new CommerceError(0, 'invalid')
        }
        for (let index = 0; index < result.items.length; index++) {
          const item = result.items[index], value = unresolved[index]
          nextOutcomes[value.id] = { status: item.status, reason: item.status === 'applied' ? null : batchReason(item.status, item.error_code) }
          if (item.proposal) resolved.set(item.proposal_id, item.proposal)
          if (item.status === 'applied') accept(item.proposal!, value)
          else if (item.status === 'failed') recovery.delete(value.id)
        }
      }
      const receipts = source.proposalIds.map(id => resolved.get(id) ?? items.find(proposal => proposal.proposal_id === id)).filter((proposal): proposal is DispatchProposal => !!proposal)
      const selectedReceipts = values.flatMap(value => { const proposal = resolved.get(value.id); return proposal ? [proposal] : [] })
      if (readDispatchReceipts(selectedReceipts, values.map(value => value.id)) && recovery.size === 0) {
        const remaining = receipts.filter(proposal => proposal.status === 'pending').length
        success({ eventKey: `dispatch-batch:${values.map(value => value.id).join(':')}`, title: '发货成功', detail: `提案确认成功，已登记${selectedReceipts.length}笔发货${remaining ? `；另${remaining}笔仍待确认` : ''}。` })
      }
      const allApplied = !!readDispatchReceipts(receipts, source.proposalIds)
      if (allApplied && recovery.size === 0) {
        done.current = true
        setCompleted(receipts)
      }
      onChanged()
    } catch (cause) {
      if (!controller.signal.aborted) {
        for (const value of values) if (recovery.has(value.id)) nextOutcomes[value.id] = { status: 'unknown', reason: '结果尚未确认' }
        fail(cause)
      }
    } finally {
      if (writer.current === controller) writer.current = null
      if (!controller.signal.aborted && !denied.current) {
        setBusy(0); setPending([...recovery.values()].filter(value => value.batch && source.proposalIds.includes(value.id)))
        setOutcomes(old => ({ ...old, ...nextOutcomes }))
        setItems(old => old.map(proposal => resolved.get(proposal.proposal_id) ?? proposal))
      }
    }
  }
  const counts = { applied: Object.values(outcomes).filter(value => value.status === 'applied').length, failed: Object.values(outcomes).filter(value => value.status === 'failed').length, unknown: pending.length }
  const confirmationCount = items.filter(proposal => selected.includes(proposal.proposal_id) && proposal.status === 'pending' && Date.parse(proposal.expires_at) > now).length
  return <section className="proposal-panel dispatch-batch-review" aria-label="批量发货方案核对" aria-busy={busy > 0}>
    <div className="card-title"><h2>核对批量发货方案</h2><button disabled={!!busy || !!completed} onClick={() => void load()}>刷新原批次</button></div>
    <p>逐笔核对商品、金额、承运商与运单号。只有点击下方明确确认，才登记所选订单发货。</p>
    {error && <p role="alert" className="safe-error">{error}</p>}
    {!!Object.keys(outcomes).length && <p role="status">已发货 {counts.applied} 笔 · 失败 {counts.failed} 笔 · 待核实 {counts.unknown} 笔</p>}
    {!!pending.length && <div className="catalog-notice"><p>原批次有 {pending.length} 笔结果待核实。恢复时逐笔查询原提案，只重试仍待确认的订单。</p><button disabled={!!busy || loading} onClick={() => void execute(true)}>查询并恢复原批次</button></div>}
    {recovery.size > pending.length && <div className="catalog-notice"><p>还有其他发货操作结果待核实，请先恢复原操作。此批次暂不可执行。</p>{onOpenRecovery && <button disabled={!!busy} onClick={onOpenRecovery}>查看并恢复原发货操作</button>}</div>}
    {loading && <p role="status">正在读取原批次发货方案…</p>}
    <div className="proposal-list">{items.map(proposal => {
      const available = proposal.status === 'pending' && Date.parse(proposal.expires_at) > now
      const queueOrder = orderPhotos.get(proposal.order.order_no), verifiedOrder = queueOrder?.order_id === proposal.order.order_id ? queueOrder : null
      return <article className="proposal-card" key={proposal.proposal_id}>
        <div className="card-title"><h3>{proposal.order.order_no}</h3><span>{proposal.status === 'applied' ? '已登记发货' : available ? '待确认 · 尚未发货' : '当前方案不可确认'}</span></div>
        {available && <label><input type="checkbox" checked={selected.includes(proposal.proposal_id)} disabled={!!busy || !!pending.length || !!completed} onChange={event => setSelected(old => event.target.checked ? [...old, proposal.proposal_id] : old.filter(id => id !== proposal.proposal_id))} />确认此订单 {proposal.order.order_no}</label>}
        <ul className="merchant-order-products">{proposal.order.items.map(line => <li key={line.product_id}><ProductThumbnail product={{ ...line, images: verifiedOrder?.items?.find(item => item.product_id === line.product_id)?.images ?? line.images }} className="merchant-order-thumbnail" /><span>{line.name} × {line.quantity}</span><strong>{money(line.line_total_minor, line.currency)}</strong></li>)}</ul>
        <p>订单金额 {money(proposal.order.total_amount_minor, proposal.order.currency)}</p>
        <dl className="shipment-facts"><div><dt>承运商</dt><dd>{proposal.input.carrier}</dd></div><div><dt>运单号</dt><dd>{proposal.input.tracking_number}</dd></div></dl>
        {outcomes[proposal.proposal_id]?.reason && <p className="safe-error">{outcomes[proposal.proposal_id].status === 'unknown' ? '待核实' : '失败'}：{outcomes[proposal.proposal_id].reason}</p>}
      </article>
    })}</div>
    {completed ? <p role="status">已发货 {completed.length} 笔，正在返回原会话结果…</p> : <button className="primary" disabled={loading || !!busy || recovery.size > 0 || confirmationCount === 0} onClick={() => void execute()}>确认发货（{confirmationCount}笔）</button>}
    {!!busy && createPortal(<div className="dispatch-batch-progress" role="status" aria-live="polite"><div><span className="dispatch-progress-spinner" /><strong>正在登记 {busy} 笔发货</strong><p>正在核对逐笔回执，请稍候…</p></div></div>, document.body)}
  </section>
}
