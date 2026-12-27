import { useSuccessFeedback } from './SuccessNotice'
import { useCallback, useEffect, useRef, useState } from 'react'
import { money } from '../components/ResultCards'
import { CommerceError, confirmedAccessDenied } from './api'
import type { DispatchProposal, DispatchProposalApi, DispatchRecovery } from './dispatchProposalApi'
import type { FulfillmentApi } from './fulfillmentApi'
import type { ShippingAddress } from './purchasingApi'
import { ShipmentTimeline } from './Fulfillment'
import { AftersaleDialog } from './AftersaleDialog'
import { ProductThumbnail } from './ProductPhoto'
import { useMerchantOrders } from '../components/MerchantOrderPhotos'
import type { MerchantOrderSummary } from './fulfillmentApi'
import './order-product-line.css'

const labels: Record<DispatchProposal['status'], string> = { pending: '待确认 · 尚未发货', applied: '已登记发货', rejected: '已拒绝 · 未执行', expired: '已过期 · 未执行', stale: '订单已变化 · 未执行，请重新提案' }
const failure = (cause: unknown) => cause instanceof CommerceError ? cause.message : '暂时无法确认结果，请查询并恢复原操作。'
const recoveryValue = (proposal: DispatchProposal, action: DispatchRecovery['action']): DispatchRecovery => ({ id: proposal.proposal_id, digest: proposal.digest, action, expected: { ...proposal.input, order_no: proposal.order.order_no, client_request_id: proposal.client_request_id } })
function matchesRecovery(proposal: DispatchProposal, value: DispatchRecovery) {
  const expected = value.expected
  return proposal.proposal_id === value.id && proposal.digest === value.digest && (!expected ||
    proposal.client_request_id === expected.client_request_id && proposal.order.order_id === expected.order_id && proposal.order.order_no === expected.order_no &&
    proposal.input.order_id === expected.order_id && proposal.input.carrier === expected.carrier && proposal.input.tracking_number === expected.tracking_number) &&
    (proposal.status !== 'applied' || !!proposal.result && proposal.result.order_id === proposal.order.order_id && proposal.result.shipment?.carrier === proposal.input.carrier && proposal.result.shipment.tracking_number === proposal.input.tracking_number)
}

function DispatchOrderSummary({ proposal: p, orders }: { proposal: DispatchProposal; orders: ReadonlyMap<string, MerchantOrderSummary> }) {
  const candidate = orders.get(p.order.order_no)
  const verified = candidate?.order_no === p.order.order_no && candidate.order_id === p.order.order_id ? candidate : null
  return <>
    <p className="muted">原订单快照 · 已付款</p>
    {p.order.items.map(line => {
      const images = line.images?.length ? line.images : verified?.items?.find(item => item.product_id === line.product_id)?.images ?? []
      return <div className="order-line order-product-line dispatch-product-line" key={line.product_id}>
        <ProductThumbnail product={{ ...line, images }} />
        <span>{line.name} × {line.quantity}<small>SKU · {line.sku}</small></span>
        <strong>{money(line.line_total_minor, line.currency)}</strong>
      </div>
    })}
    <p><strong>订单金额 {money(p.order.total_amount_minor, p.order.currency)}</strong></p>
    <dl className="shipment-facts"><div><dt>承运商</dt><dd>{p.input.carrier}</dd></div><div><dt>运单号</dt><dd>{p.input.tracking_number}</dd></div></dl>
  </>
}

export function DispatchProposals({ api, fulfillments, recovery, onForbidden, proposalId, onChanged }: { proposalId?: string; api: DispatchProposalApi; fulfillments: Pick<FulfillmentApi, 'detail'>; recovery: Map<string, DispatchRecovery>; onForbidden: () => void; onChanged?: () => void }) {
  const success = useSuccessFeedback()
  const [items, setItems] = useState<DispatchProposal[]>([]), [error, setError] = useState(''), [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false), [confirm, setConfirm] = useState<string | null>(null), [now, setNow] = useState(Date.now)
  const [pending, setPending] = useState(() => [...recovery.values()].filter(value => !value.batch))
  const [address, setAddress] = useState<{ id: string; shipping: ShippingAddress } | null>(null), [addressLoading, setAddressLoading] = useState<string | null>(null)
  const listRead = useRef<AbortController | null>(null), privateRead = useRef<AbortController | null>(null), write = useRef<AbortController | null>(null)
  const denied = useRef(false)
  const orderPhotos = useMerchantOrders(items.map(proposal => proposal.order.order_no))
  const fail = useCallback((cause: unknown) => {
    setError(failure(cause))
    if (confirmedAccessDenied(cause)) {
      denied.current = true; listRead.current?.abort(); privateRead.current?.abort(); write.current?.abort()
      setAddress(null); setAddressLoading(null); setItems([]); setConfirm(null); recovery.clear(); setPending([]); onForbidden()
    }
  }, [onForbidden, recovery])
  const load = useCallback(async () => {
    if (denied.current) return
    listRead.current?.abort(); const controller = new AbortController(); listRead.current = controller
    setLoading(true); setError(''); setConfirm(null)
    try {
      const result = proposalId ? [await api.get(proposalId, controller.signal)] : await api.list(controller.signal)
      if (!controller.signal.aborted) {
        setItems(result)
        // Only recovery's exact original GET can resolve an ambiguous mutation.
        setPending([...recovery.values()].filter(value => !value.batch))
      }
    } catch (cause) { if (!controller.signal.aborted) fail(cause) }
    finally { if (!controller.signal.aborted) setLoading(false) }
  }, [api, fail, recovery, proposalId])
  useEffect(() => {
    void load()
    const timer = setInterval(() => setNow(Date.now()), 1000)
    const protect = (event: BeforeUnloadEvent) => { if (recovery.size) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('beforeunload', protect)
    return () => { listRead.current?.abort(); privateRead.current?.abort(); write.current?.abort(); clearInterval(timer); window.removeEventListener('beforeunload', protect) }
  }, [load, recovery])
  async function showAddress(p: DispatchProposal) {
    if (denied.current) return
    privateRead.current?.abort(); setAddress(null)
    const controller = new AbortController(); privateRead.current = controller; setAddressLoading(p.proposal_id); setError('')
    try { const detail = await fulfillments.detail(p.order.order_id, controller.signal); if (!controller.signal.aborted) setAddress({ id: p.proposal_id, shipping: detail.order.shipping }) }
    catch (cause) { if (!controller.signal.aborted) fail(cause) }
    finally { if (!controller.signal.aborted) setAddressLoading(null) }
  }
  async function execute(value: DispatchRecovery, recover = false) {
    if (denied.current || value.batch || write.current || (!recover && recovery.size)) return
    if (!recover) {
      const original = items.find(proposal => proposal.proposal_id === value.id)
      if (!original || original.status !== 'pending' || !matchesRecovery(original, value) || Date.now() >= Date.parse(original.expires_at)) { setNow(Date.now()); return }
    }
    const controller = new AbortController(); write.current = controller; listRead.current?.abort()
    recovery.set(value.id, value); setPending([...recovery.values()].filter(value => !value.batch)); setBusy(true); setLoading(false); setError('')
    try {
      let result: DispatchProposal | null = null
      if (recover) {
        const current = await api.get(value.id, controller.signal)
        if (controller.signal.aborted) return
        if (!matchesRecovery(current, value)) throw new CommerceError(0, 'invalid')
        if (current.status !== 'pending') result = current
      }
      if (controller.signal.aborted) return
      result ??= value.action === 'confirm' ? await api.confirm(value.id, value.digest, controller.signal) : await api.reject(value.id, controller.signal)
      if (!matchesRecovery(result, value) || result.status === 'pending') throw new CommerceError(0, 'invalid')
      if (!controller.signal.aborted) {
        recovery.delete(value.id); setPending([...recovery.values()].filter(value => !value.batch))
        if (value.action === 'confirm' && result.status === 'applied') setConfirm(current => current === value.id ? null : current)
        if (value.action === 'confirm' && result.status === 'applied' || value.action === 'reject' && result.status === 'rejected') success({ eventKey: `dispatch-proposal:${value.id}:${result.status}`, title: value.action === 'confirm' ? '发货成功' : '发货提案已拒绝', detail: value.action === 'confirm' ? '原发货操作已确认，物流信息来源为商家录入。' : '未执行这份发货提案。' })
        setItems(old => proposalId && result!.proposal_id !== proposalId ? old : [result!, ...old.filter(p => p.proposal_id !== result!.proposal_id)].slice(0, 20))
        onChanged?.()
      }
    } catch (cause) { if (!controller.signal.aborted) fail(cause) }
    finally { if (write.current === controller) { write.current = null; if (!controller.signal.aborted) setBusy(false) } }
  }
  const blocked = busy || loading || recovery.size > 0
  const active = items.find(proposal => proposal.proposal_id === confirm)
  const activeRecovery = pending.find(value => value.id === active?.proposal_id)
  const activeExpired = !!active && now >= Date.parse(active.expires_at)
  const recoveryNotice = (value: DispatchRecovery) => <div className="catalog-notice" key={value.id}><p>{value.action === 'confirm' ? '发货确认' : '拒绝提案'}结果尚未确认，已保留原提案及操作。恢复时先查询服务器，只有仍待确认才重试原操作。</p><small>{value.id}</small><p><button disabled={busy} onClick={() => void execute(value, true)}>查询并恢复原操作</button></p></div>
  return <section className="proposal-panel dispatch-proposals" aria-label="Agent 订单发货提案">
    <div className="card-title"><div><h2>核对订单发货方案</h2><p className="muted">{proposalId ? '本次运行选中的发货提案' : '当前身份最近 20 条提案'}，有效期 15 分钟。刷新可恢复服务器永久保存的提案状态。</p></div><button disabled={busy} onClick={() => { void load(); onChanged?.() }}>刷新发货提案</button></div>
    <p className="catalog-notice">创建方案尚未发货。请核对原订单商品、金额及真实承运商和运单号；只有下面的明确确认会登记整单发货，对话中的“确认”不会执行。</p>
    {error && !active && <p className="safe-error" role="alert">{error}</p>}
    {pending.filter(value => value.id !== active?.proposal_id).map(recoveryNotice)}
    {loading && <p role="status">正在读取发货提案…</p>}
    {!loading && !items.length && !error && <p>还没有发货方案。请在 Agent 对话中提供待发货订单与实际运单信息。</p>}
    <div className="proposal-list">{items.map(p => {
      const expired = now >= Date.parse(p.expires_at), shipping = address?.id === p.proposal_id ? address.shipping : null
      return <article className="proposal-card" key={p.proposal_id}>
        <div className="card-title"><h3>{p.order.order_no}</h3><strong role="status">{p.status === 'pending' && expired ? '确认期限已到，请刷新状态' : labels[p.status]}</strong></div>
        <DispatchOrderSummary proposal={p} orders={orderPhotos} />
        <p className="muted">确认截止 {new Date(p.expires_at).toLocaleString('zh-CN')}</p>
        <button disabled={busy || addressLoading === p.proposal_id} onClick={() => { if (shipping) { privateRead.current?.abort(); setAddress(null) } else void showAddress(p) }}>{shipping ? '隐藏收货地址' : addressLoading === p.proposal_id ? '正在读取收货地址…' : '查看收货地址'}</button>
        {shipping && <div className="fulfillment-address"><h4>收货地址 · 仅本次查看</h4><p>{shipping.recipient} · {shipping.phone}</p><p>{shipping.country} {shipping.region} {shipping.city} {shipping.address_line} {shipping.postal_code}</p></div>}
        {p.status === 'pending' && !expired && <div className="proposal-actions"><button className="primary" disabled={blocked} onClick={() => { setError(''); setConfirm(p.proposal_id) }}>确认发货方案</button><button disabled={blocked} onClick={() => void execute(recoveryValue(p, 'reject'))}>拒绝发货提案</button></div>}
        {p.result && <div className="proposal-job"><h4>本次执行结果</h4><p className="muted">此记录为确认时的固定快照，后续收货不会改变此处内容。当前物流请在“发货与履约”的订单详情查看。</p><ShipmentTimeline view={p.result} /></div>}
        <details><summary>提案标识与时间</summary><p>{p.proposal_id}</p><p>创建于 {new Date(p.created_at).toLocaleString('zh-CN')}</p>{p.finished_at && <p>处理于 {new Date(p.finished_at).toLocaleString('zh-CN')}</p>}</details>
      </article>
    })}</div>
    {active && <AftersaleDialog open busy={busy} heading="确认订单发货" onClose={() => setConfirm(null)}>
      <div className="dispatch-confirmation" aria-busy={busy}>
        <h3>{active.order.order_no}</h3>
        <DispatchOrderSummary proposal={active} orders={orderPhotos} />
        <p>请确认全部商品与实际交付信息一致；本阶段不支持拆单或修改已登记运单。</p>
        <p className="muted">确认截止 {new Date(active.expires_at).toLocaleString('zh-CN')}</p>
        {error && <p className="safe-error" role="alert">{error}</p>}
        {busy ? <p role="status">正在核对发货回执，请稍候…</p> : activeRecovery ? recoveryNotice(activeRecovery) : active.status !== 'pending' ? <p role="status">{labels[active.status]}</p> : activeExpired ? <p role="status">确认期限已到，请刷新状态</p> : null}
        <div className="dispatch-confirmation-actions">
          {!activeRecovery && active.status === 'pending' && !activeExpired && <button className="primary" disabled={blocked} onClick={() => void execute(recoveryValue(active, 'confirm'))}>已核对，确认登记整单发货</button>}
          <button disabled={busy} onClick={() => setConfirm(null)}>暂不执行</button>
        </div>
      </div>
    </AftersaleDialog>}
  </section>
}
