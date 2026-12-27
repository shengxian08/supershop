import { customerOrderLabels } from '../components/resultFormatting'
import type { PurchaseOrder } from './purchasingApi'
import type { FulfillmentView } from './fulfillmentApi'
import type { OrderTracking, Presentation } from '../api/presentation'

export function customerOrderPriority(order: Pick<PurchaseOrder, 'status' | 'cancellation_requested' | 'aftersale'>): number {
  if (order.status === 'cancelled' || order.cancellation_requested || order.aftersale?.cancelled_before_dispatch) return 2
  return ['pending_payment', 'paid', 'processing'].includes(order.status) ? 0 : 1
}
export function customerOrderQueue(orders: readonly PurchaseOrder[]): PurchaseOrder[] {
  return [...orders].sort((a, b) => customerOrderPriority(a) - customerOrderPriority(b)
    || Date.parse(b.created_at) - Date.parse(a.created_at) || b.order_id.localeCompare(a.order_id))
}

export type OrderReference = { id: string; orderNo?: string } | { id?: undefined; orderNo: string }
export function boundedOrderReferences(references: readonly OrderReference[]): OrderReference[] {
  return [...new Map(references.filter(ref => ref.id || ref.orderNo).map(ref => [ref.id ? `id:${ref.id}` : `no:${ref.orderNo}`, ref])).values()].slice(0, 20)
}
export function matchesOrder(order: Pick<PurchaseOrder, 'order_id' | 'order_no'>, ref: OrderReference): boolean {
  return ref.id ? order.order_id === ref.id && (!ref.orderNo || order.order_no === ref.orderNo) : order.order_no === ref.orderNo
}
export function conversationOrderReferences(presentations: readonly (Presentation | null | undefined)[]): OrderReference[] {
  const references: OrderReference[] = []
  for (const presentation of presentations) for (const block of presentation?.blocks ?? []) {
    if (block.kind === 'portfolio_purchase') references.push({ id: block.data.order_id, orderNo: block.data.order_no })
    else if (block.kind === 'customer_orders') for (const order of block.data.items) references.push({ id: order.order_id, orderNo: order.order_no })
    else if (block.kind === 'order_detail' || block.kind === 'order_status') references.push({ orderNo: block.data.order_no })
  }
  return boundedOrderReferences(references)
}

/** Latest-first receipts bind product cards to an order from this conversation. */
export function conversationPurchaseLinks(presentations: readonly (Presentation | null | undefined)[]): Readonly<Record<string, string>> {
  const links: Record<string, string> = {}
  for (const presentation of presentations) for (const block of presentation?.blocks ?? []) {
    if (block.kind === 'portfolio_purchase' && !links[block.data.product_id] && Object.keys(links).length < 20) links[block.data.product_id] = block.data.order_id
  }
  return links
}

// Only current, owner-scoped API reads populate these facts. No address or token
// is needed to update a historical result card, and nothing goes into storage.
export interface VerifiedOrderFact {
  hidden_from_customer?: boolean
  cancellation_requested?: boolean
  cancelled_before_dispatch?: boolean
  order_id: string
  order_no: string
  status: PurchaseOrder['status']
  product_ids: readonly string[]
  fulfillment?: FulfillmentView
}
export type VerifiedOrders = Readonly<Record<string, VerifiedOrderFact>>
export const paymentConfirmed = (status: PurchaseOrder['status']) => ['paid', 'processing', 'shipped', 'delivered'].includes(status)

export function purchasedProduct(id: string, orders?: VerifiedOrders): 'paid' | 'pending' | null {
  const matching = Object.values(orders ?? {}).filter(order => order.product_ids.includes(id))
  if (matching.some(order => paymentConfirmed(order.status))) return 'paid'
  return matching.some(order => order.status === 'pending_payment') ? 'pending' : null
}

export function verifiedOrderNumber(orderNo: string, orders?: VerifiedOrders): VerifiedOrderFact | undefined {
  return Object.values(orders ?? {}).find(order => order.order_no === orderNo)
}

export function currentShipment(fact: VerifiedOrderFact | undefined, snapshot: OrderTracking['shipment']): OrderTracking['shipment'] {
  if (!fact?.fulfillment) return snapshot
  const { shipment, events } = fact.fulfillment
  // Absence of a manual dispatch action is not absence of carrier logistics.
  if (!shipment) return snapshot
  if (snapshot?.carrier === shipment.carrier && snapshot.tracking_number === shipment.tracking_number) {
    if (snapshot.status === 'delivered' || shipment.status === 'label_created' && snapshot.status !== 'label_created') return snapshot
  }
  const event = events.at(-1)
  return { carrier: shipment.carrier, tracking_number: shipment.tracking_number, status: shipment.status,
    latest_event: event ? { description: event.operation === 'receive' ? '顾客已确认收货' : '商家已登记发货，等待承运商物流更新', occurred_at: event.occurred_at, location: null } : null,
    estimated_delivery_at: null }
}

export function customerOrderStatus(order: { status: PurchaseOrder['status']; cancellation_requested?: boolean; cancelled_before_dispatch?: boolean; aftersale?: { cancelled_before_dispatch?: boolean } | null }): string {
  if ((order.cancelled_before_dispatch || order.aftersale?.cancelled_before_dispatch)) {
    if (order.status === 'refunded') return '已取消 · 已退款'
    if (order.status === 'refund_pending') return '取消已受理 · 退款处理中'
  }
  if (order.cancellation_requested && order.status === 'pending_payment') return '取消已受理 · 支付核实中'
  return customerOrderLabels[order.status]
}

