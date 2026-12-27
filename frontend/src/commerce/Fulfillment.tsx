import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { money } from '../components/ResultCards'
import { confirmedAccessDenied } from './api'
import type { Page } from './api'
import { definitivePurchaseFailure, purchaseFailure } from './purchasingApi'
import type { PurchaseOrder } from './purchasingApi'
import { validDispatch } from './fulfillmentApi'
import type { FulfillmentApi, FulfillmentPending, FulfillmentView, MerchantOrderDetail, MerchantOrderSummary } from './fulfillmentApi'
import { OrderProductLine } from './OrderProductLine'
import { usePageContext } from '../context/UiContext'
import { AftersaleDialog } from './AftersaleDialog'
import { SuccessNotice } from './SuccessNotice'

type Pending = FulfillmentPending
const forbidden = (cause: unknown) => confirmedAccessDenied(cause)
const statusLabels = { paid: '已付款 · 待发货', processing: '处理中', shipped: '已登记发货', delivered: '顾客已收货', refund_pending: '退款处理中', refunded: '已退款' }
const fulfillmentQueue = (items: MerchantOrderSummary[]) => [...items].sort((a,b) => Number(['paid','processing'].includes(b.status)) - Number(['paid','processing'].includes(a.status)) || Date.parse(b.created_at) - Date.parse(a.created_at) || b.order_id.localeCompare(a.order_id))

// Preserve the exact uncertain mutation in this authenticated workspace. Navigation
// aborts transport, but only an authoritative result or definitive rejection releases it.
function useFulfillmentWrite(api: FulfillmentApi, active: boolean, onSuccess: (view: FulfillmentView) => void, onFailure: (cause: unknown) => void, recovery?: Map<string, Pending>, recoveryKey = '') {
  const [pending, setPending] = useState<Pending | null>(() => recovery?.get(recoveryKey) ?? null), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const saved = useRef<Pending | null>(pending), request = useRef<AbortController | null>(null)
  useEffect(() => {
    return () => { request.current?.abort(); request.current = null }
  }, [active])
  useEffect(() => {
    const protect = (event: BeforeUnloadEvent) => { if (saved.current) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [])
  function remember(value: Pending | null) {
    saved.current = value; setPending(value)
    if (value) recovery?.set(recoveryKey, value)
    else recovery?.delete(recoveryKey)
  }
  async function execute(value: Pending, recover = false) {
    if (!active || request.current || (!recover && saved.current)) return
    const controller = new AbortController(); request.current = controller
    remember(value); setBusy(true); setError('')
    try {
      let view: FulfillmentView | null = null
      if (recover) {
        const current = value.kind === 'dispatch' ? (await api.detail(value.orderId, controller.signal)).fulfillment : await api.get(value.orderId, controller.signal)
        const shipment = current.shipment
        if (shipment && (value.kind === 'dispatch' ? shipment.carrier === value.body.carrier && shipment.tracking_number === value.body.tracking_number : shipment.shipment_id === value.body.shipment_id && shipment.status === 'delivered')) view = current
      }
      if (controller.signal.aborted) return
      view ??= value.kind === 'dispatch' ? await api.dispatch(value.orderId, value.body, controller.signal) : await api.receive(value.orderId, value.body, controller.signal)
      if (!controller.signal.aborted) { remember(null); onSuccess(view) }
    } catch (cause) {
      if (!controller.signal.aborted) {
        setError(purchaseFailure(cause))
        if (definitivePurchaseFailure(cause)) remember(null)
        onFailure(cause)
      }
    } finally { if (request.current === controller) { request.current = null; setBusy(false) } }
  }
  return { pending, busy: busy && !!request.current, error, execute, retry: () => saved.current ? execute(saved.current, true) : Promise.resolve() }
}

export function ShipmentTimeline({ view }: { view: FulfillmentView }) {
  return <div className="shipment-timeline">
    {!view.shipment ? <p className="muted">商家尚未登记发货。</p> : <>
      <dl className="shipment-facts"><div><dt>承运商</dt><dd>{view.shipment.carrier}</dd></div><div><dt>运单号</dt><dd>{view.shipment.tracking_number}</dd></div><div><dt>当前信息来源</dt><dd>{view.shipment.source === 'merchant_recorded' ? '商家录入' : '顾客确认'}</dd></div></dl>
      <p className="catalog-notice">此处显示商家登记与顾客确认记录，尚未接入承运商实时轨迹。</p>
      <ol>{view.events.map(event => <li key={event.operation}><strong>{event.operation === 'dispatch' ? '商家已登记发货，等待承运商物流更新' : '顾客已确认收货'}</strong><span>{new Date(event.occurred_at).toLocaleString('zh-CN')} · {event.operation === 'dispatch' ? '商家录入' : '顾客确认'}</span></li>)}</ol>
    </>}
  </div>
}

export function CustomerFulfillment({ api, order, active, onReceived, recovery, onActivity }: { api: FulfillmentApi; order: PurchaseOrder; active: boolean; onReceived: () => void; recovery?: Map<string, FulfillmentPending>; onActivity?: (value: boolean) => void }) {
  const [open, setOpen] = useState(false), [view, setView] = useState<FulfillmentView | null>(null), [confirm, setConfirm] = useState(false)
  const [receivedOrder, setReceivedOrder] = useState<string | null>(null)
  const [error, setError] = useState(''), [loading, setLoading] = useState(false)
  const detailsId = useId(), trigger = useRef<HTMLButtonElement>(null), receiptTrigger = useRef<HTMLButtonElement>(null), refreshTrigger = useRef<HTMLButtonElement>(null), confirmationHeading = useRef<HTMLHeadingElement>(null)
  const read = useRef<AbortController | null>(null)
  function focusControl(control: HTMLElement | null) {
    queueMicrotask(() => {
      const topModal = [...document.querySelectorAll<HTMLElement>('dialog[open], [role="dialog"][aria-modal="true"]')].at(-1)
      if (control?.isConnected && (!topModal || topModal.contains(control))) control.focus({ preventScroll: true })
    })
  }
  const mutation = useFulfillmentWrite(api, active, result => {
    setView(result); setConfirm(false)
    if (result.order_id === order.order_id && result.shipment?.status === 'delivered') setReceivedOrder(result.order_id)
    onReceived(); focusControl(refreshTrigger.current)
  }, cause => { if (definitivePurchaseFailure(cause)) { setView(null); setConfirm(false) } }, recovery, order.order_id)
  useEffect(() => { onActivity?.(mutation.busy || !!mutation.pending) }, [mutation.busy, mutation.pending, onActivity])
  useEffect(() => () => onActivity?.(false), [onActivity])
  const load = useCallback(async () => {
    read.current?.abort(); const controller = new AbortController(); read.current = controller
    setLoading(true); setError(''); setConfirm(false); setView(null)
    try { const result = await api.get(order.order_id, controller.signal); if (!controller.signal.aborted) setView(result) }
    catch (cause) { if (!controller.signal.aborted) { setView(null); setError(purchaseFailure(cause)) } }
    finally { if (!controller.signal.aborted) setLoading(false) }
  }, [api, order.order_id])
  useEffect(() => {
    if (!active) {
      read.current?.abort()
      setOpen(false); setConfirm(false); setView(null); setLoading(false); setError(''); setReceivedOrder(null)
    } else if (open) void load()
    return () => read.current?.abort()
  }, [active, open, load, order.status])
  const writing = mutation.busy || !!mutation.pending, blocked = writing || loading
  const canReceive = order.status === 'shipped' && view?.shipment?.status === 'label_created'
  const confirming = confirm && canReceive
  useEffect(() => { if (active && open && confirming) focusControl(confirmationHeading.current) }, [active, open, confirming])
  function closeDetails() {
    if (writing) return
    read.current?.abort(); read.current = null
    setOpen(false); setConfirm(false); setView(null); setLoading(false); setError(''); setReceivedOrder(null)
    focusControl(trigger.current)
  }
  function cancelConfirmation() {
    if (mutation.busy) return
    setConfirm(false); focusControl(receiptTrigger.current)
  }
  return <section className="fulfillment-panel" aria-label={`订单物流 ${order.order_no}`}>
    <button ref={trigger} disabled={!active} aria-haspopup="dialog" aria-expanded={active && open} aria-controls={detailsId} onClick={() => { if (active) { setOpen(true); setConfirm(false) } }}>物流与收货</button>
    {open && active && <AftersaleDialog open busy={writing} heading={confirming ? '确认收货' : '物流与收货'} onClose={confirming ? cancelConfirmation : closeDetails}>
      <div id={detailsId}>
        <p className="muted">订单：{order.order_no}</p>
        <div className="fulfillment-body" hidden={confirming}>
          {receivedOrder === order.order_id && <SuccessNotice eventKey={`receive:${receivedOrder}`} title="确认收货成功" detail="本订单已确认收货。" />}
          {error && <p role="alert" className="safe-error">{error}</p>}{mutation.error && !confirming && <p role="alert" className="safe-error">{mutation.error}</p>}
          {loading && <p role="status">正在读取物流记录…</p>}
          {view && <ShipmentTimeline view={view} />}
          <button ref={refreshTrigger} disabled={blocked} onClick={() => void load()}>刷新物流</button>
          {canReceive && <button ref={receiptTrigger} disabled={blocked} onClick={() => setConfirm(true)}>确认收货</button>}
          {mutation.pending && !confirming && <div className="catalog-notice"><p>收货请求结果尚未确认，已保留原请求。恢复时先查询服务器记录。</p><button disabled={mutation.busy} onClick={() => void mutation.retry()}>恢复并重试原收货请求</button></div>}
        </div>
        {confirming && <div role="group" aria-label="二次确认收货" className="receive-order-confirmation">
          <h3 ref={confirmationHeading} tabIndex={-1}>确认已经收到全部商品？</h3>
          {order.items.map(line => <OrderProductLine key={line.product_id} line={line} />)}
          <p className="purchase-total">订单合计 <strong>{money(order.total_amount_minor, order.currency)}</strong></p>
          <p>承运商：{view?.shipment?.carrier} · 运单号：{view?.shipment?.tracking_number}</p>
          <p>请在实际收到并核对本订单全部商品后确认。确认后订单将标记为已送达。</p>
          {mutation.error && <p role="alert" className="safe-error">{mutation.error}</p>}
          {mutation.pending && <div className="catalog-notice"><p>收货请求结果尚未确认，已保留原请求。恢复时先查询服务器记录。</p><button disabled={mutation.busy} onClick={() => void mutation.retry()}>恢复并重试原收货请求</button></div>}
          <div className="editor-actions"><button disabled={mutation.busy} onClick={cancelConfirmation}>暂不确认</button>
            <button className="primary" disabled={blocked} onClick={() => { if (view?.shipment && canReceive) void mutation.execute({ kind: 'receive', orderId: order.order_id, body: { client_request_id: crypto.randomUUID(), shipment_id: view.shipment.shipment_id } }) }}>我已收到全部商品，确认收货</button></div>
        </div>}
      </div>
    </AftersaleDialog>}
  </section>
}

export function MerchantFulfillment({ api, active, onForbidden, onChanged, refresh = 0, initialOrderId, initialOrderRequest = 0 }: { api: FulfillmentApi; active: boolean; onForbidden: () => void; onChanged?: () => void; refresh?: number; initialOrderId?: string | null; initialOrderRequest?: number }) {
  const [page, setPage] = useState<Page<MerchantOrderSummary>>({ items: [], has_more: false, next_cursor: null })
  const [detail, setDetail] = useState<MerchantOrderDetail | null>(null), [selected, setSelected] = useState<string | null>(null)
  usePageContext('fulfillment', { selection: selected ? [{ kind: 'order', id: selected, label: detail?.order.order_no ?? page.items.find(item => item.order_id === selected)?.order_no }] : [], candidates: page.items.map(item => ({ kind: 'order', id: item.order_id, label: item.order_no })), truncated: page.has_more }, active)
  const [carrier, setCarrier] = useState(''), [tracking, setTracking] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const [loading, setLoading] = useState(false), [detailLoading, setDetailLoading] = useState(false)
  const [expanded, setExpanded] = useState(false), detailId = useId()
  const [completedDispatch, setCompletedDispatch] = useState<string | null>(null), [focusAfterDispatch, setFocusAfterDispatch] = useState<string | null>(null)
  const orderButtons = useRef(new Map<string, HTMLButtonElement>())
  const detailPanel = useRef<HTMLElement>(null), detailTrigger = useRef<HTMLButtonElement | null>(null), listHeading = useRef<HTMLHeadingElement>(null)
  const listRead = useRef<AbortController | null>(null), detailRead = useRef<AbortController | null>(null)
  const consumedTarget = useRef<string | null>(null)
  const targetRead = useRef<{ key: string; controller: AbortController } | null>(null)
  const reject = useCallback((cause: unknown) => {
    setDetail(null)
    if (forbidden(cause)) { listRead.current?.abort(); detailRead.current?.abort(); setPage({ items: [], has_more: false, next_cursor: null }); setSelected(null); setExpanded(false); setCompletedDispatch(null); setFocusAfterDispatch(null); onForbidden() }
  }, [onForbidden])
  const load = useCallback(async (cursor?: string | null) => {
    listRead.current?.abort(); const controller = new AbortController(); listRead.current = controller
    setLoading(true); setError('')
    try { const result = await api.orders(cursor, controller.signal); if (!controller.signal.aborted) setPage(old => ({ ...result, items: fulfillmentQueue(cursor ? [...new Map([...old.items, ...result.items].map(o => [o.order_id, o])).values()] : result.items) })) }
    catch (cause) { if (!controller.signal.aborted) { setError(purchaseFailure(cause)); reject(cause) } }
    finally { if (!controller.signal.aborted) setLoading(false) }
  }, [api, reject])
  const select = useCallback(async (id: string, target?: string, preserveDraft = false) => {
    setCompletedDispatch(null); setFocusAfterDispatch(null)
    // A manual selection supersedes an unfinished message selection.
    if (!target && targetRead.current) consumedTarget.current = targetRead.current.key
    detailRead.current?.abort(); const controller = new AbortController(); detailRead.current = controller
    targetRead.current = target ? { key: target, controller } : null
    if (target) detailTrigger.current = null
    setExpanded(true)
    setSelected(id); setDetail(null); setDetailLoading(true)
    if (!preserveDraft) { setCarrier(''); setTracking('') }
    setError(''); setNotice('')
    try { const result = await api.detail(id, controller.signal); if (!controller.signal.aborted) setDetail(result) }
    catch (cause) { if (!controller.signal.aborted) { setError(purchaseFailure(cause)); reject(cause) } }
    finally {
      if (!controller.signal.aborted) setDetailLoading(false)
      if (targetRead.current?.controller === controller) {
        if (!controller.signal.aborted && target) consumedTarget.current = target
        targetRead.current = null
      }
    }
  }, [api, reject])
  const mutation = useFulfillmentWrite(api, active, result => {
    const status = result.shipment?.status === 'delivered' ? 'delivered' : 'shipped'
    setPage(old => ({...old,items:fulfillmentQueue(old.items.map(order=>order.order_id===result.order_id?{...order,status}:order))}))
    setDetail(old => old?.order.order_id === result.order_id ? { fulfillment: result, order: { ...old.order, status: result.shipment?.status === 'delivered' ? 'delivered' : 'shipped' } } : old)
    setNotice(result.shipment?.status === 'delivered' ? '原发货已确认，顾客已收货。' : '发货登记已确认。物流信息来源为商家录入。'); void load()
    setCompletedDispatch(result.order_id); setFocusAfterDispatch(null)
    onChanged?.()
  }, reject)
  useEffect(() => {
    if (active) void load()
    return () => {
      listRead.current?.abort(); detailRead.current?.abort()
      if (targetRead.current?.controller === detailRead.current) targetRead.current = null
      setDetailLoading(false); setLoading(false); setExpanded(false); setDetail(null)
      setCompletedDispatch(null); setFocusAfterDispatch(null)
    }
  }, [active, load])
  useEffect(() => { if (active && refresh) void load() }, [active, refresh, load])
  useEffect(() => {
    if (!active || !completedDispatch || expanded && selected !== completedDispatch) return
    const timer = setTimeout(() => {
      detailRead.current?.abort()
      if (targetRead.current) { consumedTarget.current = targetRead.current.key; targetRead.current = null }
      setExpanded(false); setDetail(null); setDetailLoading(false); setNotice('')
      setCarrier(''); setTracking('')
      setFocusAfterDispatch(completedDispatch); setCompletedDispatch(null)
    }, 1500)
    return () => clearTimeout(timer)
  }, [active, completedDispatch, expanded, selected])
  useEffect(() => {
    if (!active || expanded || !focusAfterDispatch) return
    const frame = requestAnimationFrame(() => {
      setFocusAfterDispatch(null)
      if (document.querySelector('dialog[open], [role="dialog"][aria-modal="true"]')) return
      const next = page.items.find(order => order.order_id !== focusAfterDispatch && ['paid','processing'].includes(order.status))
      const target = (next ? orderButtons.current.get(next.order_id) : null) ?? listHeading.current
      if (!target?.isConnected) return
      setSelected(next?.order_id ?? null)
      target.scrollIntoView?.({ block: next ? 'center' : 'start', behavior: 'smooth' })
      target.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(frame)
  }, [active, expanded, focusAfterDispatch, page.items])
  // Opening details is explicit so the list never fetches customer addresses.
  const blocked = mutation.busy || !!mutation.pending
  useEffect(() => {
    if (!initialOrderId) { consumedTarget.current = null; return }
    const target = `${initialOrderId}:${initialOrderRequest}`
    if (active && !blocked && consumedTarget.current !== target && targetRead.current?.key !== target) {
      void select(initialOrderId, target)
    }
  }, [active, initialOrderId, initialOrderRequest, blocked, select])
  useEffect(() => {
    if (!active || !expanded || !selected) return
    const frame = requestAnimationFrame(() => {
      const panel = detailPanel.current
      if (panel?.contains(document.activeElement) && document.activeElement !== panel) return
      panel?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' })
      panel?.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(frame)
  }, [active, expanded, selected, detail?.order.order_id])
  function closeDetails() {
    if (blocked) return
    setCompletedDispatch(null); setFocusAfterDispatch(null)
    detailRead.current?.abort()
    if (targetRead.current) { consumedTarget.current = targetRead.current.key; targetRead.current = null }
    setExpanded(false); setDetail(null); setDetailLoading(false); setError('')
    const trigger = detailTrigger.current
    queueMicrotask(() => {
      if (!document.querySelector('dialog[open]')) (trigger?.isConnected ? trigger : listHeading.current)?.focus({ preventScroll: true })
    })
  }
  const orderDetails = <section ref={detailPanel} id={`${detailId}-${selected}`} className="merchant-fulfillment-detail" aria-label="履约详情" tabIndex={-1}>
    {!detail && <p className="commerce-empty">{detailLoading ? '正在核验权限并读取详情…' : '暂未读取到详情，请重新查看本订单。'}</p>}
    {detail && detail.order.order_id === selected && <><h4>{detail.order.order_no}</h4><span className="catalog-badge">{statusLabels[detail.order.status as MerchantOrderSummary['status']]}</span>
      {detail.order.items.map(line => <OrderProductLine line={line} key={line.product_id} />)}
      <div className="fulfillment-address"><h4>收货信息</h4><p>{detail.order.shipping.recipient} · {detail.order.shipping.phone}</p><p>{detail.order.shipping.country} {detail.order.shipping.region} {detail.order.shipping.city} {detail.order.shipping.address_line} {detail.order.shipping.postal_code}</p></div>
      <ShipmentTimeline view={detail.fulfillment} />
      {detail.order.status === 'paid' && !detail.fulfillment.shipment && <form className="product-form" onSubmit={e => { e.preventDefault(); if (!blocked && validDispatch(carrier, tracking)) void mutation.execute({ kind: 'dispatch', orderId: detail.order.order_id, body: { client_request_id: crypto.randomUUID(), carrier: carrier.trim(), tracking_number: tracking } }) }}>
        <label>承运商<input required maxLength={100} value={carrier} disabled={blocked} onChange={e => setCarrier(e.target.value)} /></label>
        <label>运单号<input required maxLength={100} aria-label="运单号" pattern={'[A-Za-z0-9\\-]{1,100}'} value={tracking} disabled={blocked} onChange={e => setTracking(e.target.value)} /><small>仅支持英文字母、数字和短横线，最多 100 个字符。</small></label>
        <button className="primary" disabled={blocked || !validDispatch(carrier, tracking)}>确认登记整单发货</button>
      </form>}
    </>}
  </section>
  const feedback = <>
    {error && <p role="alert" className="safe-error">{error}</p>}{mutation.error && <p role="alert" className="safe-error">{mutation.error}</p>}
    {notice && (completedDispatch ? <SuccessNotice eventKey={`dispatch:${completedDispatch}`} title="发货成功" detail={notice} /> : <p role="status" className="purchase-notice">{notice}</p>)}
    {mutation.pending && <div className="catalog-notice"><p>发货结果尚未确认，已保留原承运商、运单及请求编号。恢复前请勿重复登记。</p><button disabled={mutation.busy} onClick={() => void mutation.retry()}>恢复并重试原发货请求</button></div>}
  </>
  return <main className="commerce-main fulfillment-workspace">
    <div className="commerce-heading"><div><p className="eyebrow">订单履约</p><h1>发货与履约</h1><p>核对已付款订单，按实际交付信息登记整单发货。</p></div></div>
    <div className="catalog-notice commerce-list-toolbar"><p>每单一次整单发货。请准确填写承运商和运单号；本阶段暂不支持拆单或修改已登记运单。</p><button disabled={loading || blocked} onClick={() => void load()}>刷新履约订单</button></div>
    {!expanded && feedback}
    <section className="commerce-card purchase-panel fulfillment-orders" aria-label="履约订单列表"><h2 ref={listHeading} tabIndex={-1}>已付款与履约订单</h2>
      {!page.items.length && !(active && expanded && selected) && <p className="commerce-empty">{loading ? '正在读取订单…' : '暂无待履约订单。'}</p>}
      {page.items.map(order => <article className="merchant-order-summary" key={order.order_id}><div className="card-title"><h3>{order.order_no}</h3><span className="catalog-badge">{statusLabels[order.status]}</span></div>{order.items?.map(line => <OrderProductLine line={line} key={line.product_id} />)}<p>{money(order.total_amount_minor, order.currency)} · {new Date(order.created_at).toLocaleString('zh-CN')}</p><button ref={node => { if (node) orderButtons.current.set(order.order_id, node); else orderButtons.current.delete(order.order_id) }} disabled={blocked || detailLoading} aria-haspopup="dialog" aria-expanded={active && expanded && selected === order.order_id} aria-controls={`${detailId}-${order.order_id}`} onClick={event => {
        detailTrigger.current = event.currentTarget
        if (expanded && selected === order.order_id && (detail || detailLoading)) closeDetails()
        else void select(order.order_id, undefined, !expanded && selected === order.order_id)
      }}>查看履约详情 · {order.order_no}</button></article>)}
      {page.has_more && <button disabled={loading || blocked} onClick={() => void load(page.next_cursor)}>加载更多履约订单</button>}
    </section>
    {selected && <AftersaleDialog open={active && expanded} busy={blocked} heading="履约详情" onClose={closeDetails}>
      {expanded && <>{feedback}{orderDetails}</>}
    </AftersaleDialog>}
  </main>
}
