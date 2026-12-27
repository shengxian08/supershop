import { uuid } from '../api/contracts'
import { CommerceError, parseImages } from './api'
import type { CommerceApi, Page, ProductImage } from './api'
import { caseStates } from './aftersalesApi'
import type { CaseState } from './aftersalesApi'

export interface InventoryView { product_id: string; on_hand: number; reserved: number; available: number; version: number }
export interface InventoryAdjustment { client_request_id: string; expected_version: number; delta: number; reason: string }
export interface InventoryEvent { event_id: string; product_id: string; operation: 'adjust' | 'reserve' | 'release' | 'consume' | 'return'; order_no: string | null; delta_on_hand: number; delta_reserved: number; on_hand: number; reserved: number; version: number; reason: string | null; occurred_at: string }
export interface CartLine { product_id: string; sku: string; name: string; quantity: number; unit_price_minor: number; currency: string; line_total_minor: number; available_quantity: number; purchasable: boolean; images?: ProductImage[] }
export interface CartView { version: number; items: CartLine[]; currency: string | null; total_amount_minor: number | null; quote_digest: string }
export interface CartChange { client_request_id: string; expected_version: number; product_id: string; quantity: number }
export interface ShippingAddress { recipient: string; phone: string; country: string; region: string; city: string; address_line: string; postal_code: string }
export interface CheckoutInput { client_request_id: string; cart_version: number; quote_digest: string; shipping: ShippingAddress }
export interface PurchaseLine { product_id: string; sku: string; name: string; quantity: number; unit_price_minor: number; line_total_minor: number; currency: string; images?: ProductImage[] }
export interface OrderAfterSale { case_id: string; status: CaseState; version: number; created_at: string; cancelled_before_dispatch?: boolean }
export interface PurchaseOrder { order_id: string; order_no: string; status: 'pending_payment' | 'paid' | 'processing' | 'shipped' | 'delivered' | 'cancelled' | 'refund_pending' | 'refunded'; currency: string; total_amount_minor: number; items: PurchaseLine[]; shipping: ShippingAddress; created_at: string; expires_at: string; cancelled_reason: 'user' | 'expired' | null; aftersale?: OrderAfterSale | null; hidden_from_customer?: boolean; cancellation_requested?: boolean }

const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const obj = (v: unknown): Record<string, unknown> => v !== null && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : invalid()
const str = (v: unknown, max = 200, empty = false): string => typeof v === 'string' && [...v].length <= max && (empty || !!v.trim()) && !/\p{C}/u.test(v) ? v : invalid()
const int = (v: unknown, min = 0, max = 9e12): number => typeof v === 'number' && Number.isSafeInteger(v) && v >= min && v <= max ? v : invalid()
const bool = (v: unknown) => typeof v === 'boolean' ? v : invalid()
const orderCursor = (v: unknown): string => typeof v === 'string' && /^[012]:/.test(v) && v.length === 38 ? `${v[0]}:${uuid(v.slice(2))}` : uuid(v)
const oneOf = <T extends string>(v: unknown, values: readonly T[]): T => typeof v === 'string' && values.includes(v as T) ? v as T : invalid()
const currency = (v: unknown) => typeof v === 'string' && /^[A-Z]{3}$/.test(v) ? v : invalid()
const date = (v: unknown) => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T/.test(v) && Number.isFinite(Date.parse(v)) ? v : invalid()
const list = <T,>(v: unknown, parse: (v: unknown) => T, key: (item: T) => string, max = 50): T[] => {
  if (!Array.isArray(v) || v.length > max) return invalid()
  const items = v.map(parse)
  return new Set(items.map(key)).size === items.length ? items : invalid()
}
export function parseInventory(value: unknown): InventoryView {
  const v = obj(value), on_hand = int(v.on_hand, 0, 1e9), reserved = int(v.reserved, 0, 1e9), available = int(v.available, 0, 1e9)
  if (on_hand - reserved !== available) return invalid()
  return { product_id: uuid(v.product_id), on_hand, reserved, available, version: int(v.version) }
}
function parseEvent(value: unknown): InventoryEvent {
  const v = obj(value), on_hand = int(v.on_hand, 0, 1e9), reserved = int(v.reserved, 0, 1e9)
  if (reserved > on_hand) return invalid()
  return { event_id: uuid(v.event_id), product_id: uuid(v.product_id), operation: oneOf(v.operation, ['adjust', 'reserve', 'release', 'consume', 'return'] as const),
    order_no: v.order_no === null ? null : str(v.order_no, 80), delta_on_hand: int(v.delta_on_hand, -1e9, 1e9), delta_reserved: int(v.delta_reserved, -1e9, 1e9), on_hand, reserved,
    version: int(v.version), reason: v.reason === null ? null : str(v.reason), occurred_at: date(v.occurred_at) }
}
export function parsePurchaseLine(value: unknown): PurchaseLine {
  const v = obj(value), quantity = int(v.quantity, 1, 99), unit_price_minor = int(v.unit_price_minor), line_total_minor = int(v.line_total_minor, 0, 9e12 * 99)
  if (!Number.isSafeInteger(unit_price_minor * quantity) || line_total_minor !== unit_price_minor * quantity) return invalid()
  return { product_id: uuid(v.product_id), sku: str(v.sku, 64), name: str(v.name), quantity, unit_price_minor, line_total_minor, currency: currency(v.currency), ...(v.images === undefined ? {} : { images: parseImages(v.images) }) }
}
export function parseCart(value: unknown): CartView {
  const v = obj(value), items = list(v.items, raw => {
    const line = obj(raw)
    return { ...parsePurchaseLine(raw), available_quantity: int(line.available_quantity, 0, 1e9), purchasable: bool(line.purchasable) }
  }, line => line.product_id)
  const c = v.currency === null ? null : currency(v.currency), total = v.total_amount_minor === null ? null : int(v.total_amount_minor)
  const digest = str(v.quote_digest, 64)
  if (!/^[0-9a-f]{64}$/.test(digest)) return invalid()
  if (!items.length ? c !== null || total !== 0 : total !== null && c === null) return invalid()
  if (c !== null && items.some(line => line.currency !== c)) return invalid()
  if (total !== null && items.reduce((sum, line) => sum + line.line_total_minor, 0) !== total) return invalid()
  return { version: int(v.version), items, currency: c, total_amount_minor: total, quote_digest: digest }
}
export function parseShipping(value: unknown): ShippingAddress {
  const v = obj(value), country = str(v.country, 2)
  if (!/^[A-Z]{2}$/.test(country)) return invalid()
  return { recipient: str(v.recipient, 80), phone: str(v.phone, 40), country, region: str(v.region, 120), city: str(v.city, 120), address_line: str(v.address_line, 300), postal_code: str(v.postal_code, 32, true) }
}
export function parseOrder(value: unknown): PurchaseOrder {
  const v = obj(value), items = list(v.items, parsePurchaseLine, line => line.product_id), c = currency(v.currency), total = int(v.total_amount_minor)
  if (!items.length || items.some(line => line.currency !== c) || items.reduce((sum, line) => sum + line.line_total_minor, 0) !== total) return invalid()
  const status = oneOf(v.status, ['pending_payment', 'paid', 'processing', 'shipped', 'delivered', 'cancelled', 'refund_pending', 'refunded'] as const)
  const cancelled_reason = v.cancelled_reason === null ? null : oneOf(v.cancelled_reason, ['user', 'expired'] as const)
  if ((status === 'cancelled') !== (cancelled_reason !== null)) return invalid()
  const a = v.aftersale == null ? null : obj(v.aftersale)
  const aftersale = a ? { case_id: uuid(a.case_id), status: oneOf(a.status, caseStates), version: int(a.version, 1), created_at: date(a.created_at), ...(a.cancelled_before_dispatch === undefined ? {} : { cancelled_before_dispatch: bool(a.cancelled_before_dispatch) }) } : null
  return { order_id: uuid(v.order_id), order_no: str(v.order_no, 80), status, currency: c, total_amount_minor: total, items,
    shipping: parseShipping(v.shipping), created_at: date(v.created_at), expires_at: date(v.expires_at), cancelled_reason, aftersale,
    ...(v.cancellation_requested === undefined ? {} : { cancellation_requested: bool(v.cancellation_requested) }),
    ...('hidden_from_customer' in v ? { hidden_from_customer: bool(v.hidden_from_customer) } : {}) }
}
export const purchaseFailure = (cause: unknown) => cause instanceof CommerceError ? cause.message : '暂时无法确认操作结果，请重试原请求。'
// Unknown errors, invalid replies and server errors may follow a committed write.
export const definitivePurchaseFailure = (cause: unknown) => cause instanceof CommerceError && cause.status >= 400 && cause.status < 500 && (cause.code !== 'unknown' || [401, 422].includes(cause.status))
export function createPurchasingApi(api: Pick<CommerceApi, 'request'>) {
  const request = <T,>(path: string, parse: (v: unknown) => T, signal?: AbortSignal, method = 'GET', body?: unknown) => api.request(path, parse, signal, method, body, undefined, 10000)
  const inventoryResult = (id: string) => (v: unknown) => { const result = parseInventory(v); return result.product_id === id ? result : invalid() }
  const orderResult = (id: string) => (v: unknown) => { const result = parseOrder(v); return result.order_id === id ? result : invalid() }
  return {
    inventory: (id: string, signal?: AbortSignal) => request(`/commerce/inventory/${uuid(id)}`, inventoryResult(id), signal),
    adjustInventory: (id: string, body: InventoryAdjustment, signal?: AbortSignal) => request(`/commerce/inventory/${uuid(id)}/adjust`, inventoryResult(id), signal, 'POST', body),
    inventoryEvents: (id: string, signal?: AbortSignal) => request(`/commerce/inventory/${uuid(id)}/events`, v => {
      const items = list(obj(v).items, parseEvent, item => item.event_id, 20)
      return items.every(item => item.product_id === id) ? items : invalid()
    }, signal),
    cart: (signal?: AbortSignal) => request('/commerce/cart', parseCart, signal),
    changeCart: (body: CartChange, signal?: AbortSignal) => request('/commerce/cart/items', parseCart, signal, 'POST', body),
    checkout: (body: CheckoutInput, signal?: AbortSignal) => request('/commerce/checkout', parseOrder, signal, 'POST', body),
    orders: (cursor?: string | null, signal?: AbortSignal) => request(`/commerce/orders${cursor ? `?cursor=${encodeURIComponent(orderCursor(cursor))}` : ''}`, (v): Page<PurchaseOrder> => {
      const raw = obj(v), items = list(raw.items, parseOrder, item => item.order_id, 20), has_more = bool(raw.has_more), next_cursor = raw.next_cursor === null ? null : orderCursor(raw.next_cursor)
      if (has_more !== (next_cursor !== null) || (has_more && !items.length)) return invalid()
      if (next_cursor?.includes(':') && next_cursor.slice(2) !== items.at(-1)?.order_id) return invalid()
      return { items, has_more, next_cursor }
    }, signal),
    order: (id: string, signal?: AbortSignal) => request(`/commerce/orders/${uuid(id)}`, orderResult(id), signal),
    visibility: (id: string, signal?: AbortSignal) => request(`/commerce/orders/${uuid(id)}/visibility`, orderResult(id), signal),
    cancel: (id: string, signal?: AbortSignal) => request(`/commerce/orders/${uuid(id)}/cancel`, orderResult(id), signal, 'POST'),
    cancelBeforeDispatch: (id: string, body: { client_request_id: string }, signal?: AbortSignal) => request(`/commerce/orders/${uuid(id)}/cancel-before-dispatch`, orderResult(id), signal, 'POST', { client_request_id: uuid(body.client_request_id) }),
  }
}
export type PurchasingApi = ReturnType<typeof createPurchasingApi>
