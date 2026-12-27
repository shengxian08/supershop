import { uuid } from '../api/contracts'
import { CommerceError } from './api'
import type { CommerceApi, Page } from './api'
import { parseOrder, parsePurchaseLine } from './purchasingApi'
import type { PurchaseLine, PurchaseOrder } from './purchasingApi'

export interface Shipment { shipment_id: string; carrier: string; tracking_number: string; status: 'label_created' | 'delivered'; source: 'merchant_recorded' | 'customer_confirmed'; created_at: string; updated_at: string }
export interface FulfillmentView { order_id: string; shipment: Shipment | null; events: { operation: 'dispatch' | 'receive'; occurred_at: string }[] }
export type MerchantOrderSummary = Pick<PurchaseOrder, 'order_id' | 'order_no' | 'currency' | 'total_amount_minor' | 'created_at'> & { status: 'paid' | 'processing' | 'shipped' | 'delivered' | 'refund_pending' | 'refunded'; items?: PurchaseLine[] }
export interface MerchantOrderDetail { order: PurchaseOrder; fulfillment: FulfillmentView }
export interface DispatchInput { client_request_id: string; carrier: string; tracking_number: string }
export interface ReceiveInput { client_request_id: string; shipment_id: string }
export type FulfillmentPending = { kind: 'dispatch'; orderId: string; body: DispatchInput } | { kind: 'receive'; orderId: string; body: ReceiveInput }
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const object = (v: unknown, keys: string[]): Record<string, unknown> => {
  if (!v || typeof v !== 'object' || Array.isArray(v) || Object.keys(v).length !== keys.length || keys.some(key => !Object.hasOwn(v, key))) return invalid()
  return v as Record<string, unknown>
}
const text = (v: unknown, max: number): string => typeof v === 'string' && !!v.trim() && [...v].length <= max && !/\p{C}/u.test(v) ? v : invalid()
const date = (v: unknown): string => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T/.test(v) && Number.isFinite(Date.parse(v)) ? v : invalid()
const queueCursor = (v: unknown): string => typeof v === 'string' && /^[01]:/.test(v) && v.length === 38 ? `${v[0]}:${uuid(v.slice(2))}` : invalid()
export const validDispatch = (carrier: string, tracking: string) => !!carrier.trim() && [...carrier].length <= 100 && !/\p{C}/u.test(carrier) && /^[A-Za-z0-9-]{1,100}$/.test(tracking)
export function parseFulfillment(value: unknown): FulfillmentView {
  const raw = object(value, ['order_id', 'shipment', 'events'])
  let shipment: Shipment | null = null
  if (raw.shipment !== null) {
    const s = object(raw.shipment, ['shipment_id', 'carrier', 'tracking_number', 'status', 'source', 'created_at', 'updated_at'])
    if (!((s.status === 'label_created' && s.source === 'merchant_recorded') || (s.status === 'delivered' && s.source === 'customer_confirmed'))) return invalid()
    const carrier = text(s.carrier, 100), tracking_number = text(s.tracking_number, 100)
    if (!validDispatch(carrier, tracking_number)) return invalid()
    shipment = { shipment_id: uuid(s.shipment_id), carrier, tracking_number, status: s.status, source: s.source as Shipment['source'], created_at: date(s.created_at), updated_at: date(s.updated_at) }
    if (Date.parse(shipment.updated_at) < Date.parse(shipment.created_at)) return invalid()
  }
  if (!Array.isArray(raw.events) || raw.events.length !== (shipment === null ? 0 : shipment.status === 'delivered' ? 2 : 1)) return invalid()
  const events = raw.events.map((value, index) => {
    const event = object(value, ['operation', 'occurred_at'])
    if (event.operation !== (index === 0 ? 'dispatch' : 'receive')) return invalid()
    return { operation: event.operation as 'dispatch' | 'receive', occurred_at: date(event.occurred_at) }
  })
  if (events.length === 2 && Date.parse(events[1].occurred_at) < Date.parse(events[0].occurred_at)) return invalid()
  return { order_id: uuid(raw.order_id), shipment, events }
}
export function parseMerchantSummary(value: unknown): MerchantOrderSummary {
    const hasItems = !!value && typeof value === 'object' && Object.hasOwn(value, 'items')
    const o = object(value, ['order_id', 'order_no', 'status', 'currency', 'total_amount_minor', 'created_at', ...(hasItems ? ['items'] : [])])
    if (!['paid', 'processing', 'shipped', 'delivered', 'refund_pending', 'refunded'].includes(o.status as string) || typeof o.currency !== 'string' || !/^[A-Z]{3}$/.test(o.currency) || typeof o.total_amount_minor !== 'number' || !Number.isSafeInteger(o.total_amount_minor) || o.total_amount_minor < 0 || o.total_amount_minor > 9e12) return invalid()
    let lines: PurchaseLine[] | undefined
    if (hasItems) {
      if (!Array.isArray(o.items) || o.items.length > 50) return invalid()
      lines = o.items.map(parsePurchaseLine)
      if (new Set(lines.map(line => line.product_id)).size !== lines.length || lines.some(line => line.currency !== o.currency) || lines.length && lines.reduce((sum, line) => sum + line.line_total_minor, 0) !== o.total_amount_minor) return invalid()
    }
    return { order_id: uuid(o.order_id), order_no: text(o.order_no, 80), status: o.status as MerchantOrderSummary['status'], currency: o.currency, total_amount_minor: o.total_amount_minor, created_at: date(o.created_at), ...(lines === undefined ? {} : { items: lines }) }
}
export function parseMerchantPage(value: unknown): Page<MerchantOrderSummary> {
  const raw = object(value, ['items', 'has_more', 'next_cursor'])
  if (!Array.isArray(raw.items) || raw.items.length > 20 || typeof raw.has_more !== 'boolean') return invalid()
  const items = raw.items.map(parseMerchantSummary)
  const next_cursor = raw.next_cursor === null ? null : queueCursor(raw.next_cursor), last=items.at(-1)
  const phase=last&&['paid','processing'].includes(last.status)?'0':'1'
  if (new Set(items.map(o => o.order_id)).size !== items.length || raw.has_more !== (next_cursor !== null) || (raw.has_more && (!items.length || next_cursor !== `${phase}:${last?.order_id}`))) return invalid()
  return { items, has_more: raw.has_more, next_cursor }
}
export function parseMerchantDetail(value: unknown): MerchantOrderDetail {
  const raw = object(value, ['order', 'fulfillment']), order = parseOrder(raw.order), fulfillment = parseFulfillment(raw.fulfillment)
  if (order.order_id !== fulfillment.order_id || !['paid', 'processing', 'shipped', 'delivered', 'refund_pending', 'refunded'].includes(order.status)) return invalid()
  if (!['refund_pending', 'refunded'].includes(order.status) && ((order.status === 'shipped') !== (fulfillment.shipment?.status === 'label_created') || (order.status === 'delivered') !== (fulfillment.shipment?.status === 'delivered'))) return invalid()
  return { order, fulfillment }
}
export function createFulfillmentApi(api: Pick<CommerceApi, 'request'>) {
  const request = <T,>(path: string, parse: (v: unknown) => T, signal?: AbortSignal, method = 'GET', body?: unknown) => api.request(path, parse, signal, method, body, undefined, 10000)
  const result = (id: string) => (v: unknown) => { const parsed = parseFulfillment(v); return parsed.order_id === id ? parsed : invalid() }
  return {
    orders: (cursor?: string | null, signal?: AbortSignal) => request(`/commerce/merchant/orders${cursor ? `?cursor=${encodeURIComponent(queueCursor(cursor))}` : ''}`, parseMerchantPage, signal),
    detail: (id: string, signal?: AbortSignal) => request(`/commerce/merchant/orders/${uuid(id)}`, v => { const parsed = parseMerchantDetail(v); return parsed.order.order_id === id ? parsed : invalid() }, signal),
    dispatch: (id: string, body: DispatchInput, signal?: AbortSignal) => request(`/commerce/merchant/orders/${uuid(id)}/dispatch`, v => {
      const parsed = result(id)(v)
      return parsed.shipment?.carrier === body.carrier && parsed.shipment.tracking_number === body.tracking_number ? parsed : invalid()
    }, signal, 'POST', body),
    get: (id: string, signal?: AbortSignal) => request(`/commerce/orders/${uuid(id)}/fulfillment`, result(id), signal),
    receive: (id: string, body: ReceiveInput, signal?: AbortSignal) => request(`/commerce/orders/${uuid(id)}/receive`, v => {
      const parsed = result(id)(v)
      return parsed.shipment?.shipment_id === body.shipment_id && parsed.shipment.status === 'delivered' ? parsed : invalid()
    }, signal, 'POST', body),
  }
}
export type FulfillmentApi = ReturnType<typeof createFulfillmentApi>
