import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { money } from '../components/ResultCards'
import { displayProductName } from '../components/resultFormatting'
import { definitivePurchaseFailure, purchaseFailure } from './purchasingApi'
import type { CartChange, CartView, CheckoutInput, OrderAfterSale, PurchaseOrder, PurchasingApi, ShippingAddress } from './purchasingApi'
import type { Page } from './api'
import { PaymentPanel } from './PaymentPanel'
import type { PaymentApi } from './paymentApi'
import type { FulfillmentApi, FulfillmentPending, FulfillmentView } from './fulfillmentApi'
import { CustomerFulfillment } from './Fulfillment'
import type { AddressBookApi } from './addressBookApi'
import { emptyShipping } from './ShippingFields'
import { CheckoutDialog } from './CheckoutDialog'
import { AftersaleDialog } from './AftersaleDialog'
import { PurchaseFeedback } from './PurchaseFeedback'
export { PurchaseFeedback } from './PurchaseFeedback'
import { ProductThumbnail } from './ProductPhoto'
import { OrderProductLine } from './OrderProductLine'
import './commerce-layout.css'
import './payment-progress-dialog.css'
import { usePageContext, useUiContext } from '../context/UiContext'
import type { UiEntity } from '../api/interaction'
import type { PurchaseActivity } from './PurchaseProgress'
import { boundedOrderReferences, matchesOrder, customerOrderStatus, customerOrderQueue, customerOrderPriority } from './purchaseState'
import type { OrderReference, VerifiedOrderFact } from './purchaseState'
import { notifyOrderChanged } from './orderChanges'
import { SuccessNotice } from './SuccessNotice'

type Pending = { kind: 'cart'; body: CartChange } | { kind: 'checkout'; body: CheckoutInput }
export type CheckoutPaymentMode = 'manual' | 'synthetic_auto' | 'unavailable'
export interface CheckoutAttempt { requestId: string; phase: 'submitting' | 'unknown' | 'created'; orderId?: string }
const mergeOrders = (a: PurchaseOrder[], b: PurchaseOrder[]) => customerOrderQueue([...new Map([...a, ...b].map(order => [order.order_id, order])).values()].filter(order => !order.hidden_from_customer))
const activeAftersale = (order: PurchaseOrder) => !!order.aftersale && !['refunded', 'rejected', 'withdrawn'].includes(order.aftersale.status)
export const cancellationAccepted = (order: PurchaseOrder) => !!order.cancellation_requested || order.status === 'cancelled' || !!order.aftersale?.cancelled_before_dispatch
function cancellationFeedback(order: Pick<PurchaseOrder, 'status' | 'aftersale'>): { title: string; detail: string } {
  if (order.status === 'cancelled') return { title: '订单取消成功', detail: '订单已取消，预留库存已释放。' }
  if (order.aftersale?.cancelled_before_dispatch && order.status === 'refund_pending') return { title: '订单取消成功', detail: '订单已取消，退款处理中；到账结果以支付渠道核实为准。' }
  if (order.aftersale?.cancelled_before_dispatch && order.status === 'refunded') return { title: '订单取消成功', detail: '订单已取消，已确认原路退款成功。' }
  return { title: '取消申请提交成功', detail: '取消申请已提交，正在核实付款与关单结果，取消进度以最新订单状态为准。' }
}
export const canCancelOrder = (order: PurchaseOrder) => !order.hidden_from_customer && !cancellationAccepted(order) && !activeAftersale(order) && ['pending_payment', 'paid', 'processing'].includes(order.status)
type ConfirmedAftersale = OrderAfterSale & { orderStatus?: PurchaseOrder['status'] }
function withConfirmedAftersale(order: PurchaseOrder, known?: ConfirmedAftersale): PurchaseOrder {
  const current = order.aftersale
  if (known?.cancelled_before_dispatch && current?.case_id === known.case_id && !current.cancelled_before_dispatch) order = { ...order, aftersale: { ...current, cancelled_before_dispatch: true } }
  if (known?.cancelled_before_dispatch && known.orderStatus === 'refund_pending' && ['pending_payment', 'paid', 'processing'].includes(order.status)) order = { ...order, status: 'refund_pending' }
  if (known && (!current || Date.parse(known.created_at) > Date.parse(current.created_at) || known.case_id === current.case_id && known.version > current.version)) {
    const { orderStatus, ...aftersale } = known
    return { ...order, aftersale, ...(orderStatus ? { status: orderStatus } : {}) }
  }
  // A terminal refund cannot regress when a read carries a new case with an older order snapshot.
  if (known?.orderStatus === 'refunded' && current?.case_id === known.case_id && current.version === known.version && order.status !== 'refunded') return { ...order, status: 'refunded' }
  return order
}
export function usePurchasing(api: PurchasingApi, fulfillments?: Pick<FulfillmentApi, 'get'>, checkoutPaymentMode: CheckoutPaymentMode = 'manual') {
  // Ownership is the authenticated workspace, not a paginated order card. Only
  // request IDs and shipment IDs are retained; no address enters browser storage.
  const fulfillmentRecovery = useRef(new Map<string, FulfillmentPending>()).current
  const paymentActivity = useRef(new Map<string, Set<string>>()).current
  const [, setActivityVersion] = useState(0)
  const notifyOrderActivity = useCallback(() => setActivityVersion(value => value + 1), [])
  const rememberPaymentActivity = useCallback((id: string, instance: string, value: boolean) => {
    const instances = paymentActivity.get(id) ?? new Set<string>()
    const changed = value ? !instances.has(instance) : instances.has(instance)
    if (value) { instances.add(instance); paymentActivity.set(id, instances) }
    else { instances.delete(instance); if (!instances.size) paymentActivity.delete(id) }
    if (changed) notifyOrderActivity()
  }, [paymentActivity, notifyOrderActivity])
  const confirmedAftersales = useRef(new Map<string, ConfirmedAftersale>())
  const orderReadSequence = useRef(0)
  const observedOrders = useRef(new Map<string, { sequence: number; order: PurchaseOrder }>())
  const paymentAnnouncements = useRef(new Set<string>())
  const orderLifetime = useRef({ active: true })
  const hiddenOrders = useRef(new Set<string>())
  const cancelRequest = useRef<{ orderId: string; body: { client_request_id: string } } | null>(null)
  const cancellationControl = useRef<AbortController | null>(null)
  const observedFulfillments = useRef(new Map<string, { sequence: number; view: FulfillmentView }>())
  const [cart, setCart] = useState<CartView | null>(null), [pending, setPending] = useState<Pending | null>(null)
  const [checkoutAttempt, setCheckoutAttempt] = useState<CheckoutAttempt | null>(null)
  const checkoutControl = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const [noticeEvent, setNoticeEvent] = useState<{ key: string; title: string } | null>(null)
  const [shipping, setShipping] = useState(emptyShipping), [confirmed, setConfirmed] = useState(false)
  const [quantityDrafts, setQuantityDrafts] = useState<Record<string, string>>({})
  const quantitiesDirty = !!cart?.items.some(line => quantityDrafts[line.product_id] !== undefined && Number(quantityDrafts[line.product_id]) !== line.quantity)
  const [orders, setOrders] = useState<Page<PurchaseOrder>>({ items: [], has_more: false, next_cursor: null })
  const [ordersBusy, setOrdersBusy] = useState(false), [ordersError, setOrdersError] = useState('')
  const [orderReadErrors, setOrderReadErrors] = useState<Record<string, string>>({})
  const [orderStatuses, setOrderStatuses] = useState<Record<string, PurchaseOrder['status']>>({})
  const [verifiedOrders, setVerifiedOrders] = useState<Record<string, VerifiedOrderFact>>({})
  const rememberOrderStatuses = useCallback((rows: PurchaseOrder[]) => {
    setOrderStatuses(old => rows.every(order => old[order.order_id] === order.status) ? old
      : { ...old, ...Object.fromEntries(rows.map(order => [order.order_id, order.status])) })
    setVerifiedOrders(old => {
      const facts = rows.map(order => ({ order_id: order.order_id, order_no: order.order_no, status: order.status, cancellation_requested: order.cancellation_requested, cancelled_before_dispatch: order.aftersale?.cancelled_before_dispatch, product_ids: order.items.map(item => item.product_id), ...('hidden_from_customer' in order ? { hidden_from_customer: order.hidden_from_customer } : {}) }))
      return facts.every(fact => old[fact.order_id]?.status === fact.status && old[fact.order_id]?.order_no === fact.order_no && old[fact.order_id]?.hidden_from_customer === fact.hidden_from_customer && old[fact.order_id]?.cancellation_requested === fact.cancellation_requested && old[fact.order_id]?.cancelled_before_dispatch === fact.cancelled_before_dispatch && old[fact.order_id]?.product_ids.join() === fact.product_ids.join()) ? old
        : { ...old, ...Object.fromEntries(facts.map(fact => [fact.order_id, { ...old[fact.order_id], ...fact }])) }
    })
  }, [])
  const [latest, setLatest] = useState<PurchaseOrder | null>(null), [cancelPending, setCancelPending] = useState<string | null>(null)
  const [cancelInFlight, setCancelInFlight] = useState<string | null>(null)
  const [cancelSuccess, setCancelSuccess] = useState<{ orderId: string; orderNo: string; revision: number; title: string; detail: string } | null>(null)
  const cancellationRevision = useRef(0)
  const cancelBlockReason = useCallback((id: string) => {
    if (paymentActivity.has(id)) return '付款或关单请求结果尚未确认，请先在付款面板核对原请求。'
    if ([...fulfillmentRecovery.values()].some(value => value.orderId === id)) return '收货请求结果尚未确认，请先在物流与收货中核对原请求。'
    return cancelRequest.current && cancelRequest.current.orderId !== id ? '另一笔订单的取消结果尚未确认，请先核对原请求。' : ''
  }, [fulfillmentRecovery, paymentActivity])
  const recordOrder = useCallback((response: PurchaseOrder, focus = false, sequence = ++orderReadSequence.current, announcePayment = false) => {
    const known = observedOrders.current.get(response.order_id)
    const source = known && known.sequence > sequence ? known.order : response
    if (source.hidden_from_customer === true) hiddenOrders.current.add(source.order_id)
    else if (source.hidden_from_customer === false && activeAftersale(source)) {
      hiddenOrders.current.delete(source.order_id)
    }
    if (source.aftersale?.cancelled_before_dispatch) {
      const a = source.aftersale, knownCase = confirmedAftersales.current.get(source.order_id)
      if (!knownCase || a.case_id === knownCase.case_id && (a.version > knownCase.version || a.version === knownCase.version && knownCase.orderStatus !== 'refunded') || Date.parse(a.created_at) > Date.parse(knownCase.created_at)) confirmedAftersales.current.set(source.order_id, { ...a, orderStatus: source.status })
    }
    const current = withConfirmedAftersale(source, confirmedAftersales.current.get(response.order_id))
    const accepted = known?.order.cancellation_requested ? { ...current, cancellation_requested: true } : current
    const order = hiddenOrders.current.has(current.order_id) ? { ...accepted, hidden_from_customer: true } : accepted
    observedOrders.current.set(order.order_id, { sequence: Math.max(sequence, known?.sequence ?? 0), order })
    // Only a current authenticated read can invalidate merchant views. Checkout
    // receipts and history loads may be old snapshots; no order facts are sent.
    if (announcePayment && orderLifetime.current.active && ['paid', 'processing'].includes(response.status)
      && ['paid', 'processing'].includes(order.status) && !cancellationAccepted(order)
      && (!order.aftersale || ['rejected', 'withdrawn'].includes(order.aftersale.status))
      && !paymentAnnouncements.current.has(order.order_id)) {
      paymentAnnouncements.current.add(order.order_id)
      while (paymentAnnouncements.current.size > 256) paymentAnnouncements.current.delete(paymentAnnouncements.current.values().next().value!)
      notifyOrderChanged(order.order_id)
    }
    if (!known || sequence >= known.sequence) setOrderReadErrors(old => { if (!(order.order_id in old)) return old; const next = { ...old }; delete next[order.order_id]; return next })
    if (cancelRequest.current?.orderId === order.order_id && cancellationAccepted(order)) { cancelRequest.current = null; setCancelPending(null) }
    rememberOrderStatuses([order])
    setOrders(old => ({ ...old, items: mergeOrders(old.items, [order]) }))
    setLatest(old => order.hidden_from_customer ? old?.order_id === order.order_id ? null : old : focus || old?.order_id === order.order_id ? order : old)
    return order
  }, [rememberOrderStatuses])
  const refreshOrderStates = useCallback(async (references: readonly OrderReference[], signal: AbortSignal) => {
    const wanted = boundedOrderReferences(references)
    if (!wanted.length || signal.aborted) return
    const sequence = ++orderReadSequence.current, found = new Set<OrderReference>(), cursors = new Set<string>()
    const shipmentOrders: PurchaseOrder[] = []
    let cursor: string | null = null
    // Existing list reads do not run checkout expiration or release inventory.
    // Search only bounded owned pages; never guess an ID from an order number.
    for (let pageNumber = 0; pageNumber < 5; pageNumber++) {
      const page = await api.orders(cursor, signal)
      if (signal.aborted) return
      for (const response of page.items) {
        const matches = wanted.filter(ref => matchesOrder(response, ref))
        if (!matches.length) continue
        matches.forEach(ref => found.add(ref))
        const order = recordOrder(response, false, sequence, true)
        if (fulfillments && ['shipped', 'delivered'].includes(order.status)) shipmentOrders.push(order)
      }
      if (found.size === wanted.length || !page.has_more || !page.next_cursor || cursors.has(page.next_cursor)) break
      cursor = page.next_cursor; cursors.add(cursor)
    }
    let shipmentReadFailed = false
    for (const order of shipmentOrders) {
      try {
        const known = observedFulfillments.current.get(order.order_id)
        if (known?.view.shipment && (order.status !== 'delivered' || known.view.shipment.status === 'delivered')) continue
        const view = await fulfillments!.get(order.order_id, signal)
        if (signal.aborted) return
        if (view.order_id !== order.order_id) throw new Error('Fulfillment identity mismatch')
        const observed = observedOrders.current.get(order.order_id)
        if (observed && observed.sequence > sequence) continue
        if (view.shipment && view.shipment.status !== (order.status === 'delivered' ? 'delivered' : 'label_created')) continue
        const latest = observedFulfillments.current.get(order.order_id)
        if (latest && (latest.sequence > sequence || latest.view.shipment?.status === 'delivered' && view.shipment?.status !== 'delivered' || latest.view.shipment && (!view.shipment || Date.parse(latest.view.shipment.updated_at) > Date.parse(view.shipment.updated_at)))) continue
        observedFulfillments.current.set(order.order_id, { sequence, view })
        setVerifiedOrders(old => old[order.order_id] ? { ...old, [order.order_id]: { ...old[order.order_id], fulfillment: view } } : old)
      } catch {
        if (signal.aborted) return
        shipmentReadFailed = true
      }
    }
    if (shipmentReadFailed) throw new Error('Some shipment states are unavailable')
  }, [api, fulfillments, recordOrder])
  const readOrderDetails = useCallback(async (id: string, signal?: AbortSignal) => {
    const sequence = ++orderReadSequence.current
    const lifetime = orderLifetime.current
    const order = await api.order(id, signal)
    if (order.order_id !== id) throw new Error('Order identity mismatch')
    // A closed dialog must neither publish data nor invalidate a newer read.
    return signal?.aborted || !lifetime.active ? order : recordOrder(order, false, sequence, true)
  }, [api, recordOrder])
  const recordAftersale = useCallback((orderId: string, value: OrderAfterSale, orderStatus?: PurchaseOrder['status']) => {
    const known = confirmedAftersales.current.get(orderId)
    if (known?.case_id === value.case_id && known.cancelled_before_dispatch) value = { ...value, cancelled_before_dispatch: true }
    if (!known || Date.parse(value.created_at) > Date.parse(known.created_at) || value.case_id === known.case_id && (value.version > known.version || value.version === known.version && orderStatus !== undefined && known.orderStatus !== orderStatus)) confirmedAftersales.current.set(orderId, { ...value, ...(orderStatus ? { orderStatus } : {}) })
    const update = (order: PurchaseOrder) => withConfirmedAftersale(order, confirmedAftersales.current.get(order.order_id))
    setOrders(old => ({ ...old, items: customerOrderQueue(old.items.map(update)) })); setLatest(old => old ? update(old) : old)
    const acceptedStatus = confirmedAftersales.current.get(orderId)?.orderStatus
    if (acceptedStatus) {
      setOrderStatuses(old => ({ ...old, [orderId]: acceptedStatus }))
      setVerifiedOrders(old => old[orderId] ? { ...old, [orderId]: { ...old[orderId], status: acceptedStatus, cancelled_before_dispatch: confirmedAftersales.current.get(orderId)?.cancelled_before_dispatch } } : old)
    }
  }, [])
  const lock = useRef(false), orderLock = useRef(false), pendingRef = useRef<Pending | null>(null)
  const cartRead = useRef<AbortController | null>(null), orderRead = useRef<AbortController | null>(null)
  useEffect(() => {
    const lifetime = { active: true }; orderLifetime.current = lifetime
    return () => {
      lifetime.active = false
      orderRead.current?.abort()
      cancellationControl.current?.abort()
      checkoutControl.current?.abort()
      // StrictMode restarts effects with the same refs. Release only a read-owned
      // lock; an old read must never block or overwrite the new lifetime's read.
      if (cartRead.current) { cartRead.current.abort(); cartRead.current = null; lock.current = false }
    }
  }, [])
  useEffect(() => {
    const protect = (event: BeforeUnloadEvent) => { if (pending || cancelPending || fulfillmentRecovery.size) { event.preventDefault(); event.returnValue = '' } }
    window.addEventListener('beforeunload', protect)
    return () => window.removeEventListener('beforeunload', protect)
  }, [pending, cancelPending, fulfillmentRecovery])
  function remember(request: Pending | null) { pendingRef.current = request; setPending(request) }
  const refresh = useCallback(async () => {
    if (lock.current) return
    const control = new AbortController(); cartRead.current = control
    lock.current = true; setBusy(true); setError(''); setConfirmed(false)
    try {
      const current = await api.cart(control.signal)
      if (!control.signal.aborted && cartRead.current === control) setCart(current)
    } catch (cause) {
      if (!control.signal.aborted && cartRead.current === control) { setCart(null); setError(purchaseFailure(cause)) }
    } finally {
      if (cartRead.current === control) { cartRead.current = null; lock.current = false; setBusy(false) }
    }
  }, [api])
  const loadOrders = useCallback(async (cursor?: string | null) => {
    if (orderLock.current) return
    orderRead.current?.abort(); const control = new AbortController(); orderRead.current = control
    setOrdersBusy(true); setOrdersError('')
    const sequence = ++orderReadSequence.current
    try {
      const response = await api.orders(cursor, control.signal)
      if (!control.signal.aborted) {
        const page = { ...response, items: customerOrderQueue(response.items.map(order => recordOrder(order, false, sequence)).filter(order => !order.hidden_from_customer)) }
        setOrders(old => ({ ...page, items: cursor ? mergeOrders(old.items, page.items) : page.items }))
        setLatest(old => old ? page.items.find(order => order.order_id === old.order_id) ?? old : old)
      }
    } catch (cause) { if (!control.signal.aborted) setOrdersError(purchaseFailure(cause)) }
    finally { if (!control.signal.aborted) setOrdersBusy(false) }
  }, [api, recordOrder])
  async function execute(request: Pending): Promise<boolean> {
    let acknowledged = false
    const automatic = request.kind === 'checkout' && checkoutPaymentMode === 'synthetic_auto'
    const control = automatic ? new AbortController() : null
    if (control) {
      checkoutControl.current = control
      setCheckoutAttempt({ requestId: request.body.client_request_id, phase: 'submitting' })
    }
    // Caller owns the synchronous lock, including the initial cart read.
    remember(request); setError(''); setNotice(''); setNoticeEvent(null); setConfirmed(false)
    try {
      if (request.kind === 'checkout') {
        const response = control ? await api.checkout(request.body, control.signal) : await api.checkout(request.body)
        if (control?.signal.aborted) return false
        acknowledged = true
        const order = recordOrder(response)
        setLatest(order); setOrders(old => ({ ...old, items: mergeOrders(old.items, [order]) }))
        if (automatic) {
          setCheckoutAttempt({ requestId: request.body.client_request_id, phase: 'created', orderId: order.order_id })
          setNotice('订单已创建，模拟付款结果以服务器最新订单状态为准。')
        } else {
          setNoticeEvent({ key: request.body.client_request_id, title: order.status === 'pending_payment' ? '订单提交成功' : '原订单已确认' })
          setNotice(order.status === 'pending_payment' ? '订单已确认，库存已预留。请打开订单的微信支付面板完成付款。' : `已确认原订单：${customerOrderStatus(order)}。请核对下方当前状态。`)
        }
      } else {
        await api.changeCart(request.body)
        acknowledged = true
        setNoticeEvent({ key: request.body.client_request_id, title: request.body.quantity === 0 ? '商品移除成功' : '购物车更新成功' })
        setNotice(request.body.quantity === 0 ? '已从购物车移除。' : '购物车已更新。购物车中的商品尚未预留库存。')
      }
      remember(null); setCart(null)
      // A replay may return an old cart receipt. Read current cart before another write.
      const current = control ? await api.cart(control.signal) : await api.cart()
      if (!control?.signal.aborted) { setCart(current); setQuantityDrafts({}) }
    } catch (cause) {
      if (control?.signal.aborted) return acknowledged
      setError(purchaseFailure(cause))
      if (automatic && !acknowledged) setCheckoutAttempt(definitivePurchaseFailure(cause) ? null : { requestId: request.body.client_request_id, phase: 'unknown' })
      if (definitivePurchaseFailure(cause)) { remember(null); setCart(null) }
    } finally {
      if (checkoutControl.current === control) checkoutControl.current = null
      lock.current = false
      if (!control?.signal.aborted) setBusy(false)
    }
    return acknowledged
  }
  async function add(id: string): Promise<boolean> {
    if (lock.current || pendingRef.current) return false
    lock.current = true; setBusy(true); setError(''); setConfirmed(false)
    try {
      const current = await api.cart(); setCart(current); setQuantityDrafts({})
      const quantity = (current.items.find(item => item.product_id === id)?.quantity ?? 0) + 1
      if (quantity > 99) { setError('每件商品最多购买 99 件。'); lock.current = false; setBusy(false); return false }
      return await execute({ kind: 'cart', body: { client_request_id: crypto.randomUUID(), expected_version: current.version, product_id: id, quantity } })
    } catch (cause) { setError(purchaseFailure(cause)); lock.current = false; setBusy(false); return false }
  }
  async function change(id: string, quantity: number) {
    if (lock.current || pendingRef.current || !cart || !Number.isInteger(quantity) || quantity < 0 || quantity > 99) return
    lock.current = true; setBusy(true)
    await execute({ kind: 'cart', body: { client_request_id: crypto.randomUUID(), expected_version: cart.version, product_id: id, quantity } })
  }
  async function checkout() {
    if (checkoutPaymentMode === 'unavailable' || lock.current || pendingRef.current || !cart || !confirmed || quantitiesDirty || !cart.items.length || cart.total_amount_minor === null || cart.items.some(item => !item.purchasable || item.quantity > item.available_quantity)) return
    const address = Object.fromEntries(Object.entries(shipping).map(([key, value]) => [key, value.trim()])) as unknown as ShippingAddress
    if (!/^[A-Z]{2}$/.test(address.country) || Object.entries(address).some(([key, value]) => (key !== 'postal_code' && !value) || /\p{C}/u.test(value))) { setError('请填写完整且有效的收货信息。'); return }
    lock.current = true; setBusy(true)
    await execute({ kind: 'checkout', body: { client_request_id: crypto.randomUUID(), cart_version: cart.version, quote_digest: cart.quote_digest, shipping: address } })
  }
  async function retry() {
    if (lock.current || !pendingRef.current) return
    lock.current = true; setBusy(true); await execute(pendingRef.current)
  }
  const readOrder = useCallback(async (id: string, focus = false) => {
    if (orderLock.current) return
    orderLock.current = true; orderRead.current?.abort(); setOrdersBusy(true); setOrdersError('')
    const sequence = ++orderReadSequence.current
    const lifetime = orderLifetime.current
    setOrderReadErrors(old => { if (!(id in old)) return old; const next = { ...old }; delete next[id]; return next })
    try {
      const response = await api.order(id)
      if (response.order_id !== id) throw new Error('Order identity mismatch')
      if (lifetime.active) recordOrder(response, focus, sequence, true)
    } catch (cause) {
      if ((observedOrders.current.get(id)?.sequence ?? 0) > sequence) return
      const message = purchaseFailure(cause)
      setOrdersError(message); setOrderReadErrors(old => ({ ...old, [id]: message }))
    } finally { orderLock.current = false; setOrdersBusy(false) }
  }, [api, recordOrder])
  async function cancelOrder(id: string): Promise<boolean> {
    const blocked = cancelBlockReason(id)
    if (blocked) { setOrdersError(blocked); return false }
    if (cancellationControl.current || orderLock.current) return false
    const known = observedOrders.current.get(id)?.order
    if (!cancelRequest.current && known && !canCancelOrder(known)) { setOrdersError('当前订单状态不支持取消，请刷新订单核对。'); return false }
    const controller = new AbortController(); cancellationControl.current = controller; setCancelInFlight(id)
    const previous = cancelRequest.current
    const request = previous ?? { orderId: id, body: { client_request_id: crypto.randomUUID() } }
    cancelRequest.current = request; setCancelPending(id); setOrdersBusy(true); setOrdersError(''); setCancelSuccess(null)
    const accepted = (order: PurchaseOrder) => {
      recordOrder(order)
      setCancelSuccess({ orderId: id, orderNo: order.order_no, revision: ++cancellationRevision.current, ...cancellationFeedback(order) })
      notifyOrderChanged(id)
      return true
    }
    let submitted = false
    try {
      if (previous) {
        const current = await api.order(id, controller.signal)
        if (controller.signal.aborted) return false
        if (current.order_id !== id) throw new Error('Order identity mismatch')
        if (cancellationAccepted(current)) return accepted(current)
        recordOrder(current)
        // A shipment or unrelated aftersale can reject this request authoritatively.
        // Replay the original UUID and let the server validate the current state.
      }
      submitted = true
      const response = await api.cancelBeforeDispatch(id, request.body, controller.signal)
      if (controller.signal.aborted) return false
      if (response.order_id !== id || !cancellationAccepted(response)) throw new Error('Cancellation receipt mismatch')
      return accepted(response)
    } catch (cause) {
      if (!controller.signal.aborted) {
        setOrdersError(purchaseFailure(cause))
        if (submitted && definitivePurchaseFailure(cause)) { cancelRequest.current = null; setCancelPending(null) }
      }
      return false
    } finally {
      if (cancellationControl.current === controller) {
        cancellationControl.current = null
        if (!controller.signal.aborted) { setCancelInFlight(null); setOrdersBusy(false) }
      }
    }
  }
  return { cart, pending, busy, error, notice, checkoutPaymentMode, checkoutAttempt, clearCheckoutAttempt: () => { if (!pendingRef.current) setCheckoutAttempt(null) }, ...(noticeEvent ? { noticeEvent } : {}), ...(cancelInFlight ? { cancelInFlight } : {}), shipping, confirmed, orders, ordersBusy, ordersError, orderReadErrors, orderStatuses, verifiedOrders, recordOrder, readOrderDetails, refreshOrderStates, latest, cancelPending, cancelSuccess, fulfillmentRecovery, cancelOrder, cancelBlockReason, rememberPaymentActivity, notifyOrderActivity,
    quantityDrafts, quantitiesDirty, setQuantityDraft: (id: string, value: string) => { if (!pendingRef.current) { setQuantityDrafts(old => ({ ...old, [id]: value })); setConfirmed(false) } },
    setShipping: (value: ShippingAddress) => { if (!pendingRef.current) { setShipping(value); setConfirmed(false) } }, setConfirmed,
    refresh, loadOrders, add, change, checkout, retry, readOrder, recordAftersale }
}
export type PurchaseWorkspace = ReturnType<typeof usePurchasing>

export function Purchasing({ model, active, checkoutAllowed = true, cartEntryRequest, payments, fulfillments, addresses, onAftersale, onViewAftersale, focusOrderId, focusOrderRequest, autoPaymentOrderId, purchaseActivity, onViewPurchaseProgress }: { model: PurchaseWorkspace; active: boolean; checkoutAllowed?: boolean; cartEntryRequest?: number; payments?: PaymentApi; fulfillments?: FulfillmentApi; addresses?: AddressBookApi; onAftersale?: (order: PurchaseOrder) => void; onViewAftersale?: (caseId: string) => void; focusOrderId?: string | null; focusOrderRequest?: number; autoPaymentOrderId?: string | null; purchaseActivity?: PurchaseActivity | null; onViewPurchaseProgress?: () => void }) {
  const [sourceDiscussion, setDiscussion] = useState<UiEntity[] | null>(null)
  const uiContext = useUiContext()
  const [checkoutOpen, setCheckoutOpen] = useState(false)
  const checkoutPosition = useRef(0)
  const checkoutFocusGuard = useRef<(() => void) | null>(null)
  const [checkoutFocus, setCheckoutFocus] = useState<{ orderId: string; position: number } | null>(null)
  const [cancelTarget, setCancelTarget] = useState<PurchaseOrder | null>(null)
  const cancellationNotice = useRef<HTMLDivElement>(null), refreshedCancellation = useRef(0)
  const cancellationProgress = useRef<HTMLDivElement>(null)
  const historyHeading = useRef<HTMLHeadingElement>(null)
  const orderCards = useRef(new Map<string, HTMLElement>()), cancellationPosition = useRef(0)
  const cancellationModalWatch = useRef<MutationObserver | null>(null)
  const [focusCancellation, setFocusCancellation] = useState<{ orderId: string; position: number } | null>(null)
  const [locatedOrder, setLocatedOrder] = useState<{ orderId: string } | null>(null)
  const checkoutVisible = checkoutOpen || model.pending?.kind === 'checkout'
  const selectedOrder = model.latest?.hidden_from_customer ? null : model.latest
  const latestOrderId = selectedOrder?.order_id
  const displayedOrder = focusOrderRequest !== undefined && focusOrderId
    ? selectedOrder?.order_id === focusOrderId ? selectedOrder : null
    : purchaseActivity ? selectedOrder?.order_id === purchaseActivity.orderId ? selectedOrder : null : selectedOrder
  const sourceSelection: UiEntity[] = sourceDiscussion ?? []
  const discussion = uiContext.context?.page === 'purchases' ? uiContext.context.selection : uiContext.activePage === 'purchases' ? [] : sourceSelection
  const isDiscussed = (entity: UiEntity) => discussion.some(item => item.kind === entity.kind && item.id.toLowerCase() === entity.id.toLowerCase())
  function toggleDiscussion(entity: UiEntity) {
    const next = isDiscussed(entity) ? discussion.filter(item => item.kind !== entity.kind || item.id.toLowerCase() !== entity.id.toLowerCase()) : [entity]
    setDiscussion(next); uiContext.replaceSelection('purchases', next)
  }
  usePageContext('purchases', { selection: sourceSelection, candidates: [...(model.cart?.items.map(item => ({ kind: 'product' as const, id: item.product_id, label: item.name })) ?? []), ...model.orders.items.map(item => ({ kind: 'order' as const, id: item.order_id, label: item.order_no }))], truncated: model.orders.has_more,
    previews: [...model.orders.items, ...(displayedOrder ? [displayedOrder] : [])].filter(order => sourceSelection.some(entity => entity.kind === 'order' && entity.id === order.order_id)).map(order => ({ kind: 'order', id: order.order_id, products: order.items, amount_minor: order.total_amount_minor, currency: order.currency, amount_label: '订单合计', status: customerOrderStatus(order) })) }, active)
  const { refresh, loadOrders, readOrder } = model
  const completedCancellation = model.cancelSuccess
  const currentCancellation = completedCancellation ? model.orders.items.find(order => order.order_id === completedCancellation.orderId) ?? (model.latest?.order_id === completedCancellation.orderId ? model.latest : null) : null
  const cancellationCopy = currentCancellation && cancellationAccepted(currentCancellation) ? cancellationFeedback(currentCancellation) : completedCancellation
  const cancellationStarted = completedCancellation?.orderId === cancelTarget?.order_id && !!completedCancellation
  const cancellationConfirmed = cancellationCopy?.title === '订单取消成功'
  const cancellationSucceeded = cancellationStarted && cancellationConfirmed
  const cancellationBusy = !!model.cancelInFlight
  const cancellationProcessing = active && (cancellationBusy || cancellationStarted && !cancellationConfirmed && !model.ordersError)
  function closeCancellation() {
    if (cancellationStarted && !cancellationConfirmed && completedCancellation) {
      refreshedCancellation.current = completedCancellation.revision
      cancellationPosition.current++; setFocusCancellation(null)
    }
    setCancelTarget(null)
  }
  useEffect(() => {
    const position = cancellationPosition
    if (!active) {
      setCancelTarget(null); setFocusCancellation(null); setLocatedOrder(null)
      if (completedCancellation) refreshedCancellation.current = completedCancellation.revision
    }
    return () => { position.current++ }
  }, [active, completedCancellation])
  useEffect(() => {
    cancellationPosition.current++
    setFocusCancellation(null); setLocatedOrder(null)
  }, [focusOrderId, focusOrderRequest, cartEntryRequest])
  function openCancellation(order: PurchaseOrder) {
    cancellationPosition.current++
    setFocusCancellation(null); setLocatedOrder(null); setCancelTarget(order)
  }
  useEffect(() => {
    if (!active || !completedCancellation || !cancellationConfirmed || refreshedCancellation.current === completedCancellation.revision) return
    const position = cancellationPosition.current
    const timer = setTimeout(() => {
      refreshedCancellation.current = completedCancellation.revision
      const shouldPosition = cancellationSucceeded || !cancelTarget
      if (cancellationSucceeded) setCancelTarget(null)
      // The refreshed head may contain a new next order or no actionable orders.
      // Resolve that read before choosing a target; do not read/open its details.
      void loadOrders().then(() => {
        if (shouldPosition && position === cancellationPosition.current) setFocusCancellation({ orderId: completedCancellation.orderId, position })
      })
    }, cancellationSucceeded ? 1500 : 0)
    return () => clearTimeout(timer)
  }, [active, completedCancellation, cancellationConfirmed, cancellationSucceeded, cancelTarget, loadOrders])
  useEffect(() => {
    if (!active || !completedCancellation) return
    // Remember supersession even when a newer modal closes before the list read.
    const supersede = () => {
      const own = cancellationNotice.current?.closest('dialog')
      const progress = cancellationProgress.current?.closest('dialog')
      if (![...document.querySelectorAll('dialog[open], [role="dialog"][aria-modal="true"]')].some(modal => modal !== own && modal !== progress)) return
      cancellationPosition.current++; setFocusCancellation(null)
      watch.disconnect()
      if (cancellationModalWatch.current === watch) cancellationModalWatch.current = null
    }
    const watch = new MutationObserver(supersede)
    cancellationModalWatch.current = watch
    watch.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['open', 'aria-modal'] })
    supersede()
    return () => { watch.disconnect(); if (cancellationModalWatch.current === watch) cancellationModalWatch.current = null }
  }, [active, completedCancellation])
  useEffect(() => {
    if (!active || focusCancellation === null) return
    if (cancelTarget || checkoutVisible || focusCancellation.position !== cancellationPosition.current) { setFocusCancellation(null); return }
    if (model.ordersBusy) return
    const frame = requestAnimationFrame(() => {
      setFocusCancellation(null)
      cancellationModalWatch.current?.disconnect(); cancellationModalWatch.current = null
      if (document.querySelector('dialog[open], [role="dialog"][aria-modal="true"]')) return
      const next = model.orders.items.find(order => order.order_id !== focusCancellation.orderId && !order.hidden_from_customer && customerOrderPriority(order) === 0)
      const card = next ? orderCards.current.get(next.order_id) : null
      const target = card?.isConnected ? card : historyHeading.current
      target?.scrollIntoView?.({ block: 'start', behavior: 'smooth' })
      target?.focus({ preventScroll: true })
      setLocatedOrder(card?.isConnected && next ? { orderId: next.order_id } : null)
    })
    return () => cancelAnimationFrame(frame)
  }, [active, cancelTarget, checkoutVisible, focusCancellation, model.ordersBusy, model.orders.items])
  useEffect(() => {
    if (!active || !locatedOrder) return
    const clear = () => setLocatedOrder(current => current === locatedOrder ? null : current)
    const timer = setTimeout(clear, 3000)
    window.addEventListener('pointerdown', clear, true); window.addEventListener('keydown', clear, true)
    return () => {
      clearTimeout(timer)
      window.removeEventListener('pointerdown', clear, true); window.removeEventListener('keydown', clear, true)
    }
  }, [active, locatedOrder])
  const focusedRead = useRef<string | null>(null)
  const focusedOrderElement = useRef<HTMLElement>(null)
  const pageStart = useRef<HTMLElement>(null)
  const positionedOrder = useRef<string | null>(null)
  const positionedCart = useRef<number | undefined>(undefined)
  useEffect(() => { if (active) { void refresh(); void loadOrders() } }, [active, refresh, loadOrders])
  useEffect(() => {
    if (!active || !focusOrderId) { focusedRead.current = null; return }
    const request = `${focusOrderId}:${focusOrderRequest ?? ''}`
    if (!model.ordersBusy && focusedRead.current !== request) { focusedRead.current = request; void readOrder(focusOrderId, true) }
  }, [active, focusOrderId, focusOrderRequest, readOrder, model.ordersBusy])
  const displayedOrderId = displayedOrder?.order_id
  useEffect(() => {
    if (!active || cartEntryRequest === undefined || positionedCart.current === cartEntryRequest) return
    const frame = requestAnimationFrame(() => {
      positionedCart.current = cartEntryRequest
      pageStart.current?.scrollIntoView?.({ block: 'start', behavior: 'instant' })
      pageStart.current?.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(frame)
  }, [active, cartEntryRequest])
  useEffect(() => {
    if (!active || focusOrderRequest === undefined || displayedOrderId !== focusOrderId) return
    const key = `${focusOrderId}:${focusOrderRequest}`
    if (positionedOrder.current === key) return
    const frame = requestAnimationFrame(() => {
      positionedOrder.current = key
      const node = focusedOrderElement.current
      node?.scrollIntoView?.({ block: 'start', behavior: 'smooth' })
      node?.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(frame)
  }, [active, focusOrderId, focusOrderRequest, displayedOrderId])
  useEffect(() => { if (latestOrderId && model.checkoutPaymentMode !== 'synthetic_auto') setCheckoutOpen(false) }, [latestOrderId, model.checkoutPaymentMode])
  useEffect(() => {
    const position = checkoutPosition, guard = checkoutFocusGuard
    position.current++
    guard.current?.(); guard.current = null
    setCheckoutFocus(null)
    if (model.checkoutPaymentMode === 'synthetic_auto') setCheckoutOpen(false)
    return () => { position.current++; guard.current?.(); guard.current = null }
  }, [active, checkoutAllowed, focusOrderId, focusOrderRequest, cartEntryRequest, model.checkoutPaymentMode])
  useEffect(() => {
    if (!active || !checkoutAllowed || !checkoutFocus || model.ordersBusy || checkoutVisible) return
    const frame = requestAnimationFrame(() => {
      setCheckoutFocus(null)
      checkoutFocusGuard.current?.(); checkoutFocusGuard.current = null
      if (checkoutFocus.position !== checkoutPosition.current || document.querySelector('dialog[open], [role="dialog"][aria-modal="true"]')) return
      const card = orderCards.current.get(checkoutFocus.orderId)
        ?? (displayedOrderId === checkoutFocus.orderId ? focusedOrderElement.current?.querySelector<HTMLElement>('.purchase-order') : null)
      if (!card?.isConnected) return
      card.scrollIntoView?.({ block: 'start', behavior: 'smooth' }); card.focus({ preventScroll: true })
      setLocatedOrder({ orderId: checkoutFocus.orderId })
    })
    return () => cancelAnimationFrame(frame)
  }, [active, checkoutAllowed, checkoutFocus, checkoutVisible, displayedOrderId, model.ordersBusy, model.orders.items])
  function completeCheckout(orderId: string) {
    const position = checkoutPosition.current
    const own = document.querySelector('.checkout-dialog[open]')
    const supersede = () => { checkoutPosition.current++; setCheckoutFocus(null); checkoutFocusGuard.current?.(); checkoutFocusGuard.current = null }
    const check = () => {
      if ([...document.querySelectorAll('dialog[open], [role="dialog"][aria-modal="true"]')].some(dialog => dialog !== own)) supersede()
    }
    const watch = new MutationObserver(check)
    checkoutFocusGuard.current?.()
    checkoutFocusGuard.current = () => { watch.disconnect(); window.removeEventListener('pointerdown', supersede, true); window.removeEventListener('keydown', supersede, true) }
    watch.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['open', 'aria-modal'] })
    window.addEventListener('pointerdown', supersede, true); window.addEventListener('keydown', supersede, true)
    check()
    setCheckoutOpen(false)
    void loadOrders().then(() => {
      if (position === checkoutPosition.current) setCheckoutFocus({ orderId, position })
    })
  }
  const blocked = !checkoutAllowed || model.busy || !!model.pending || !!(purchaseActivity && ['buying', 'checking', 'unknown'].includes(purchaseActivity.phase))
  const canCheckout = model.checkoutPaymentMode !== 'unavailable' && !model.quantitiesDirty && !!model.cart?.items.length && model.cart.total_amount_minor !== null && model.cart.items.every(item => item.purchasable && item.available_quantity >= item.quantity)
  return <main ref={pageStart} tabIndex={-1} className="commerce-main purchasing commerce-layout">
    <div className="commerce-heading"><div><h1>购物车与订单</h1><p>查看购买进度与订单，需要结算时再填写收货信息。</p></div>{purchaseActivity && onViewPurchaseProgress && <button type="button" onClick={onViewPurchaseProgress}>查看本次购买进度</button>}</div>
    <div className="purchase-grid commerce-split commerce-split-cart checkout-closed">
      <section className="commerce-card purchase-panel commerce-panel" aria-label="购物车">
        <div className="card-title commerce-panel-header"><h2>购物车</h2><button disabled={model.busy} onClick={() => void model.refresh()}>刷新购物车</button></div>
        <div className={`commerce-panel-body${!model.cart?.items.length ? ' commerce-panel-empty' : ''}`}>
        {!model.cart ? <p className="commerce-empty">{model.busy ? '正在读取购物车…' : '请刷新购物车以读取最新报价。'}</p> : <>
          {model.cart.items.map(line => <article className="cart-line" key={line.product_id}>
            <div className="cart-product-heading"><ProductThumbnail product={line} /><div><h3>{displayProductName(line.name)}</h3><p className="muted">{line.sku} · 单价 {money(line.unit_price_minor, line.currency)}</p></div></div>
            <div className="cart-line-controls"><form className="cart-quantity" onSubmit={e => { e.preventDefault(); const q = Number(new FormData(e.currentTarget).get('quantity')); void model.change(line.product_id, q) }}><label>数量<input name="quantity" aria-label={`数量 · ${displayProductName(line.name)}`} type="number" min={1} max={99} step={1} required value={model.quantityDrafts[line.product_id] ?? line.quantity} onChange={e => model.setQuantityDraft(line.product_id, e.target.value)} disabled={blocked} /></label><button disabled={blocked}>更新数量</button></form>
              <button aria-label={`移除 ${displayProductName(line.name)}`} disabled={blocked} onClick={() => void model.change(line.product_id, 0)}>移除</button><strong>{money(line.line_total_minor, line.currency)}</strong></div>
            <p className={line.purchasable && line.available_quantity >= line.quantity ? 'muted' : 'safe-error'}>{line.purchasable ? `当前可售 ${line.available_quantity} 件` : '该商品当前不可购买'}{line.available_quantity < line.quantity ? ' · 库存不足' : ''}</p>
            <button type="button" className="subtle order-discuss" aria-label={`讨论商品 ${displayProductName(line.name)}`} aria-pressed={isDiscussed({ kind: 'product', id: line.product_id })} onClick={() => toggleDiscussion({ kind: 'product', id: line.product_id, label: line.name })}>{isDiscussed({ kind: 'product', id: line.product_id }) ? '取消讨论' : '讨论此商品'}</button>
          </article>)}
          {!model.cart.items.length && <p className="commerce-empty">购物车为空，先去商品浏览添加商品。</p>}
        </>}
        </div>
        {model.cart && <footer className="commerce-panel-footer">
          <p className="purchase-total">服务器合计 <strong>{model.cart.currency && model.cart.total_amount_minor !== null ? money(model.cart.total_amount_minor, model.cart.currency) : '暂无可结算的同币种报价'}</strong></p>
          <p className="muted">购物车不占库存。价格、上下架状态或数量变化后需要重新核对。</p>
          {model.quantitiesDirty && <p className="catalog-notice">数量有未提交修改，请先点击“更新数量”，读取新的服务器合计后再结算。</p>}
          {model.checkoutPaymentMode === 'unavailable' && <p className="catalog-notice">暂时无法确认演示支付配置，请刷新页面后再结算。</p>}
          <button className="primary" type="button" aria-haspopup="dialog" disabled={blocked || !canCheckout} onClick={() => { checkoutPosition.current++; setCheckoutFocus(null); model.clearCheckoutAttempt(); setCheckoutOpen(true) }}>去结算</button>
        </footer>}
      </section>
    </div>
    {displayedOrder && <section ref={focusedOrderElement} tabIndex={-1} className="commerce-card purchase-panel latest-order" aria-label="本次订单"><h2>本次订单</h2><OrderCard order={displayedOrder} model={model} payments={payments} fulfillments={fulfillments} onAftersale={onAftersale} onViewAftersale={onViewAftersale} active={active} autoPayment={autoPaymentOrderId === displayedOrder.order_id} onDiscuss={() => toggleDiscussion({ kind: 'order', id: displayedOrder.order_id, label: displayedOrder.order_no })} discussionSelected={isDiscussed({ kind: 'order', id: displayedOrder.order_id })} onCancel={openCancellation} /></section>}
    <details className="purchase-help"><summary>订单与付款说明</summary><p className="catalog-notice">{model.checkoutPaymentMode === 'synthetic_auto' || autoPaymentOrderId ? '演示订单使用模拟付款；付款与订单状态以服务器最新核实结果为准。' : model.checkoutPaymentMode === 'unavailable' ? '演示支付配置尚未确认，请刷新页面后再结算。' : '下单后预留库存 15 分钟。使用微信扫码付款；已发起支付的订单，取消或超时后须核实支付与关单结果再释放库存。'}</p></details>
    {!checkoutVisible && <PurchaseFeedback model={model} />}
    {model.cancelPending && <section className="catalog-notice" aria-label="订单取消结果核对">
      <p>订单 {model.verifiedOrders[model.cancelPending]?.order_no ?? model.cancelPending.slice(0, 8)} 的取消结果尚未确认，已保留原请求。请先核对服务器记录。</p>
      <button type="button" disabled={model.ordersBusy} onClick={() => { if (model.cancelPending) void model.cancelOrder(model.cancelPending) }}>核对并恢复原取消请求</button>
    </section>}
    <CheckoutDialog open={checkoutVisible} active={active && checkoutAllowed} model={model} addresses={addresses} payments={payments} blocked={blocked} canCheckout={canCheckout}
      onClose={() => { checkoutPosition.current++; setCheckoutFocus(null); setCheckoutOpen(false) }} onComplete={completeCheckout} />
    <section className="commerce-card purchase-panel purchase-history" aria-label="历史订单">
      <div className="card-title"><h2 ref={historyHeading} tabIndex={-1}>历史订单</h2><button disabled={model.ordersBusy} onClick={() => void model.loadOrders()}>刷新订单</button></div>
      {active && completedCancellation && cancellationCopy && cancellationConfirmed && (!cancelTarget || cancellationSucceeded) && <SuccessNotice eventKey={`cancel:${completedCancellation.revision}`} title={cancellationCopy.title} detail={cancellationCopy.detail} />}
      <p className="muted">可恢复当前账号已创建的订单；每页最多 20 条。结算结果未知时，可在这里核对记录并重试原结算请求。</p>
      {model.ordersError && <p role="alert" className="safe-error">{model.ordersError}</p>}
      {!model.orders.items.length && <p className="commerce-empty">{model.ordersBusy ? '正在读取订单…' : '暂无已创建的订单。'}</p>}
      {model.orders.items.filter(order => !order.hidden_from_customer).map(order => <OrderCard key={order.order_id} located={active && locatedOrder?.orderId === order.order_id} orderRef={node => { if (node) orderCards.current.set(order.order_id, node); else orderCards.current.delete(order.order_id) }} order={order} model={model} payments={payments} fulfillments={fulfillments} onAftersale={onAftersale} onViewAftersale={onViewAftersale} active={active} autoPayment={autoPaymentOrderId === order.order_id} onDiscuss={() => toggleDiscussion({ kind: 'order', id: order.order_id, label: order.order_no })} discussionSelected={isDiscussed({ kind: 'order', id: order.order_id })} onCancel={openCancellation} />)}
      {model.orders.has_more && <button disabled={model.ordersBusy} onClick={() => void model.loadOrders(model.orders.next_cursor)}>加载更多订单</button>}
    </section>
    {cancelTarget && active && <AftersaleDialog open busy={model.ordersBusy || cancellationBusy} heading="取消订单" onClose={closeCancellation}>
      <div ref={cancellationNotice} />
      <h3>{cancellationStarted ? '订单取消结果' : '确认取消这笔订单？'}</h3><p>{cancelTarget.order_no}</p>
      {cancelTarget.items.map(line => <OrderProductLine key={line.product_id} line={line} />)}
      <p className="purchase-total">订单合计 <strong>{money(cancelTarget.total_amount_minor, cancelTarget.currency)}</strong></p>
      {!cancellationStarted && <p>{cancelTarget.status === 'pending_payment' ? '服务器会先核实付款与关单结果，确认后再释放库存。若已付款，将按实际支付结果处理原路退款。' : '已付款订单取消受理后将原路退款，退款完成时间以支付渠道核实结果为准。'}</p>}
      {model.ordersError && <p role="alert" className="safe-error">{model.ordersError}</p>}
      {model.cancelPending === cancelTarget.order_id && !model.ordersBusy && !cancellationBusy && <p className="catalog-notice">原取消请求结果尚未确认，将先核对原订单。</p>}
      <div className="editor-actions"><button disabled={model.ordersBusy || cancellationBusy} onClick={closeCancellation}>{cancellationStarted ? '关闭' : '暂不取消'}</button>
        {!cancellationStarted && <button className="primary order-cancel-confirm" disabled={model.ordersBusy || cancellationBusy} onClick={() => void model.cancelOrder(cancelTarget.order_id)}>{model.cancelPending === cancelTarget.order_id ? '核对原取消请求' : '确认取消订单'}</button>}</div>
    </AftersaleDialog>}
    {cancellationProcessing && <AftersaleDialog open busy={cancellationBusy} heading="取消订单进度" onClose={closeCancellation}>
      <div ref={cancellationProgress} className="payment-feedback" role="status" aria-live="polite" aria-busy="true">
        <span className="payment-wait-icon" aria-hidden="true" />
        <h3>取消订单中</h3>
        <p>{cancellationStarted ? '取消申请已提交，正在核实付款与关单结果。' : '正在核实订单并处理取消请求，请勿重复提交。'}</p>
        {!cancellationBusy && <div className="payment-feedback-actions"><button type="button" onClick={closeCancellation}>稍后查看</button></div>}
      </div>
    </AftersaleDialog>}
  </main>
}
function OrderCard({ order, model, payments, fulfillments, active, onAftersale, onViewAftersale, autoPayment = false, onDiscuss, discussionSelected, onCancel, orderRef, located = false }: { order: PurchaseOrder; model: PurchaseWorkspace; payments?: PaymentApi; fulfillments?: FulfillmentApi; active: boolean; onAftersale?: (order: PurchaseOrder) => void; onViewAftersale?: (caseId: string) => void; autoPayment?: boolean; onDiscuss?: () => void; discussionSelected?: boolean; onCancel: (order: PurchaseOrder) => void; orderRef?: (node: HTMLElement | null) => void; located?: boolean }) {
  const [paymentPending, setPaymentPending] = useState(false), [receiptPending, setReceiptPending] = useState(false)
  const paymentInstance = useId(), receiptState = useRef(false)
  const rememberPayment = model.rememberPaymentActivity
  const notifyActivity = model.notifyOrderActivity
  const paymentChanged = useCallback((value: boolean) => { setPaymentPending(value); rememberPayment(order.order_id, paymentInstance, value) }, [order.order_id, paymentInstance, rememberPayment])
  const receiptChanged = useCallback((value: boolean) => {
    setReceiptPending(value)
    if (receiptState.current !== value) { receiptState.current = value; notifyActivity() }
  }, [notifyActivity])
  const cancellationBlocked = !!model.cancelBlockReason(order.order_id) || paymentPending || receiptPending || model.ordersBusy || !active
  return <article ref={orderRef} tabIndex={-1} className={`purchase-order${located ? ' order-auto-located' : ''}`}>
    <h3 className="commerce-detail-id">{order.order_no}</h3>
    <div className="card-title"><p className="muted">创建于 {new Date(order.created_at).toLocaleString('zh-CN')}</p><div className="order-status-badges"><span className="catalog-badge">{customerOrderStatus(order)}</span>{order.aftersale && <span className="catalog-badge order-aftersale-status">{order.aftersale.status === 'refunded' ? '售后已完成' : order.aftersale.status === 'rejected' ? '售后已拒绝' : order.aftersale.status === 'withdrawn' ? '售后已撤回' : '售后处理中'}</span>}</div></div>
    {order.items.map(line => <OrderProductLine line={line} key={line.product_id} />)}
    <p className="purchase-total">订单合计 <strong>{money(order.total_amount_minor, order.currency)}</strong></p>
    {order.status === 'pending_payment' && <ReservationCountdown expires={order.expires_at} />}
    {order.status === 'cancelled' && <p className="muted">{order.cancelled_reason === 'expired' ? '超时取消，库存预留已释放。' : '主动取消，库存预留已释放。'}</p>}
    <details><summary>收货信息</summary><p>{order.shipping.recipient} · {order.shipping.phone}</p><p>{order.shipping.country} {order.shipping.region} {order.shipping.city} {order.shipping.address_line} {order.shipping.postal_code}</p></details>
    <div className="editor-actions order-actions"><button type="button" className="order-discuss" aria-pressed={!!discussionSelected} aria-label={`讨论订单 ${order.order_no}`} onClick={onDiscuss}>{discussionSelected ? '取消讨论' : '讨论此订单'}</button><button disabled={model.ordersBusy} onClick={() => void model.readOrder(order.order_id)}>刷新此订单</button>
      <span className="order-outcome-actions">{order.aftersale ? <button type="button" aria-label={`查看售后详情 · ${order.order_no}`} disabled={!onViewAftersale} onClick={() => onViewAftersale?.(order.aftersale!.case_id)}>查看售后详情</button> : onAftersale && ['paid', 'processing', 'shipped', 'delivered'].includes(order.status) && <button type="button" aria-label={`申请整单售后 · ${order.order_no}`} onClick={() => onAftersale(order)}>申请整单售后</button>}
      {canCancelOrder(order) && <button type="button" className="order-cancel" aria-label={`取消订单 · ${order.order_no}`} disabled={cancellationBlocked} onClick={() => onCancel(order)}>取消订单</button>}
      </span>
      </div>
    {['refund_pending', 'refunded'].includes(order.status) && <p className="catalog-notice">原支付已付款；{order.status === 'refunded' ? '已确认原路退款成功。' : '退款处理中，尚未确认退款成功。'}请在“我的售后”查看明细。</p>}
    {fulfillments && ['paid', 'processing', 'shipped', 'delivered'].includes(order.status) && <CustomerFulfillment api={fulfillments} order={order} active={active} recovery={model.fulfillmentRecovery} onReceived={() => void model.readOrder(order.order_id)} onActivity={receiptChanged} />}
    {order.status === 'pending_payment' && autoPayment && <p role="status" className="catalog-notice">模拟付款自动处理中，请等待服务器确认。</p>}
    {order.status === 'pending_payment' && payments && !autoPayment && model.checkoutPaymentMode !== 'unavailable' && <PaymentPanel api={payments} order={order} active={active} hideCancellation mode={model.checkoutPaymentMode}
      onSettled={() => { void model.readOrder(order.order_id); void model.refresh() }} onCancelOrder={() => onCancel(order)} onActivity={paymentChanged} />}
  </article>
}
function ReservationCountdown({ expires }: { expires: string }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer) }, [])
  const seconds = Math.max(0, Math.ceil((Date.parse(expires) - now) / 1000))
  return <p className="catalog-notice">{seconds > 0 ? `库存预留剩余 ${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒` : '预留时间已到，请刷新订单确认服务器释放结果。'}</p>
}
