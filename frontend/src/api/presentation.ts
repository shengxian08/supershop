import { parseTaskOutcome } from './taskOutcome'
import type { TaskOutcome } from './taskOutcome'
import { parseImages } from '../commerce/api'
import type { ProductImage } from '../commerce/api'
import { parseProductSpecifications } from './productSpecifications'
import type { ProductSpecifications } from './productSpecifications'
export type { ProductSpecifications } from './productSpecifications'
export interface Product {
  product_id: string; sku: string; name: string; price_minor: number; currency: string
  specifications?: ProductSpecifications | null; available?: number | null; observed_at?: string | null
  images?: ProductImage[] | null
}
export interface ProductDetail extends Product { description: string }
export interface ProductComparison { items: Product[]; has_more: boolean; observed_at: string }
export interface PurchaseQuote {
  lines: { product: Product; quantity: number; subtotal_minor: number; stock_sufficient: boolean }[]
  currency: string; subtotal_minor: number; stock_sufficient: boolean; observed_at: string
  shipping_minor: null; discount_minor: null; total_minor: null; reserved: false; requires_revalidation: true
}
export interface CustomerOrders {
  intent?: 'order_lookup' | 'tracking' | 'aftersale_request'
  items: { order_id: string; order_no: string; status: OrderState; currency: string | null
    total_amount_minor: number | null; created_at: string; item_names: string[]
    item_products?: { product_id: string; name: string }[] | null }[]
  has_more: boolean; next_cursor: string | null; observed_at: string
}
export interface CartLine { product_id: string; sku: string; name: string; quantity: number; unit_price_minor: number; currency: string; line_total_minor: number; available_quantity: number; purchasable: boolean }
export interface CartResult { cart_version: number; item_count: number; items: CartLine[]; currency: string | null; total_amount_minor: number | null; has_more: boolean; next_offset: number | null }
export type OrderState = 'pending_payment' | 'paid' | 'processing' | 'shipped' | 'delivered' | 'cancelled' | 'refund_pending' | 'refunded'
export type ShipmentState = 'label_created' | 'in_transit' | 'out_for_delivery' | 'delivered' | 'exception'
export interface OrderDetail {
  order_no: string; status: OrderState; created_at: string; currency: string | null; total_amount_minor: number | null
  items: { line_no: number; sku_snapshot: string; product_name_snapshot: string; quantity: number; unit_price_minor: number }[]
  items_has_more: boolean
}
export interface OrderTracking {
  order_no: string; status: OrderState
  shipment: null | { carrier: string; tracking_number: string; status: ShipmentState
    latest_event: null | { description: string; occurred_at: string; location: string | null }
    estimated_delivery_at: string | null }
}
export type ResultBlock =
  | { kind: 'agent_task'; data: TaskOutcome }
  | { kind: 'portfolio_purchase'; data: { order_id: string; order_no: string; status: OrderState; product_id: string; quantity: number; total_amount_minor: number; currency: 'CNY' } }
  | { kind: 'cart'; data: CartResult }
  | { kind: 'product_search'; data: { items: Product[]; has_more: boolean; next_offset: number | null; display_mode?: 'search' | 'recommendation' } }
  | { kind: 'product_detail'; data: ProductDetail }
  | { kind: 'product_comparison'; data: ProductComparison }
  | { kind: 'purchase_quote'; data: PurchaseQuote }
  | { kind: 'customer_orders'; data: CustomerOrders }
  | { kind: 'order_detail'; data: OrderDetail }
  | { kind: 'order_status'; data: OrderTracking }
export interface Presentation { version: 1; blocks: ResultBlock[]; truncated: boolean }

const fail = (): never => { throw new Error('Invalid presentation') }
const obj = (v: unknown): Record<string, unknown> => v !== null && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : fail()
const str = (v: unknown): string => typeof v === 'string' ? v : fail()
const num = (v: unknown): number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0 ? v : fail()
const bool = (v: unknown): boolean => typeof v === 'boolean' ? v : fail()
const rows = (v: unknown): unknown[] => Array.isArray(v) ? v : fail()
const currency = (v: unknown): string => typeof v === 'string' && /^[A-Z]{3}$/.test(v) ? v : fail()
const date = (v: unknown): string => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}T/.test(v) && Number.isFinite(Date.parse(v)) ? v : fail()
const nullable = <T,>(v: unknown, parse: (v: unknown) => T): T | null => v === null ? null : parse(v)
const boundedText = (v: unknown, max: number): string => { const value = str(v); return value.length <= max ? value : fail() }
const oneOf = <T extends string>(v: unknown, values: readonly T[]): T => typeof v === 'string' && values.includes(v as T) ? v as T : fail()
const orderState = (v: unknown) => oneOf(v, ['pending_payment', 'paid', 'processing', 'shipped', 'delivered', 'cancelled', 'refund_pending', 'refunded'] as const)
const uuid = (v: unknown): string => {
  const id = str(v)
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id) ? id : fail()
}
function specifications(v: unknown): ProductSpecifications {
  return parseProductSpecifications(v, fail)
}
function product(v: unknown): Product {
  const p = obj(v), id = str(p.product_id)
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) return fail()
  return { product_id: id, sku: str(p.sku), name: str(p.name), price_minor: num(p.price_minor), currency: currency(p.currency),
    ...('images' in p ? { images: nullable(p.images, parseImages) } : {}),
    ...('specifications' in p ? { specifications: nullable(p.specifications, specifications) } : {}),
    ...('available' in p ? { available: nullable(p.available, num) } : {}),
    ...('observed_at' in p ? { observed_at: nullable(p.observed_at, date) } : {}) }
}
function block(v: unknown): ResultBlock {
  const b = obj(v), d = obj(b.data)
  switch (b.kind) {
    case 'agent_task': return { kind: b.kind, data: parseTaskOutcome(d) }
    case 'portfolio_purchase': {
      const quantity = num(d.quantity), amount = num(d.total_amount_minor)
      if (quantity < 1 || quantity > 5 || amount < 1 || amount > 200000 || d.currency !== 'CNY') return fail()
      return { kind: b.kind, data: { order_id: uuid(d.order_id), order_no: str(d.order_no),
        status: orderState(d.status), product_id: uuid(d.product_id), quantity,
        total_amount_minor: amount, currency: 'CNY' } }
    }
    case 'cart': return { kind: b.kind, data: cart(d) }
    case 'product_search': return { kind: b.kind, data: { items: rows(d.items).map(product), has_more: bool(d.has_more), next_offset: nullable(d.next_offset, num), display_mode: 'display_mode' in d ? oneOf(d.display_mode, ['search', 'recommendation'] as const) : 'search' } }
    case 'product_detail': return { kind: b.kind, data: { ...product(d), description: str(d.description) } }
    case 'product_comparison': return { kind: b.kind, data: { items: rows(d.items).map(product), has_more: bool(d.has_more), observed_at: date(d.observed_at) } }
    case 'purchase_quote': return { kind: b.kind, data: purchaseQuote(d) }
    case 'customer_orders': {
      const hasMore = bool(d.has_more), nextCursor = nullable(d.next_cursor, value => boundedText(value, 256))
      if (hasMore !== (nextCursor !== null)) return fail()
      return { kind: b.kind, data: { ...(d.intent == null ? {} : { intent: oneOf(d.intent, ['order_lookup', 'tracking', 'aftersale_request'] as const) }), has_more: hasMore, next_cursor: nextCursor, observed_at: date(d.observed_at), items: rows(d.items).map(value => {
        const o = obj(value)
        return { order_id: uuid(o.order_id), order_no: str(o.order_no), status: orderState(o.status),
          currency: nullable(o.currency, currency), total_amount_minor: nullable(o.total_amount_minor, num),
          created_at: date(o.created_at), item_names: rows(o.item_names).map(str),
          ...('item_products' in o ? { item_products: nullable(o.item_products, value => {
            const products = rows(value)
            if (products.length > 6) return fail()
            return products.map(value => {
              const item = obj(value), name = str(item.name)
              if (!name.length || [...name].length > 200) return fail()
              return { product_id: uuid(item.product_id), name }
            })
          }) } : {}) }
      }) } }
    }
    case 'order_detail': return { kind: b.kind, data: { order_no: str(d.order_no), status: orderState(d.status), created_at: date(d.created_at), currency: nullable(d.currency, currency), total_amount_minor: nullable(d.total_amount_minor, num), items_has_more: bool(d.items_has_more), items: rows(d.items).map(value => {
      const item = obj(value)
      return { line_no: num(item.line_no), sku_snapshot: str(item.sku_snapshot), product_name_snapshot: str(item.product_name_snapshot), quantity: num(item.quantity), unit_price_minor: num(item.unit_price_minor) }
    }) } }
    case 'order_status': return { kind: b.kind, data: { order_no: str(d.order_no), status: orderState(d.status), shipment: nullable(d.shipment, value => {
      const s = obj(value)
      return { carrier: str(s.carrier), tracking_number: str(s.tracking_number), status: oneOf(s.status, ['label_created', 'in_transit', 'out_for_delivery', 'delivered', 'exception'] as const), estimated_delivery_at: nullable(s.estimated_delivery_at ?? null, date), latest_event: nullable(s.latest_event ?? null, value => {
        const e = obj(value)
        return { description: str(e.description), occurred_at: date(e.occurred_at), location: nullable(e.location ?? null, str) }
      }) }
    }) } }
    default: return fail()
  }
}

function purchaseQuote(d: Record<string, unknown>): PurchaseQuote {
  if (d.shipping_minor !== null || d.discount_minor !== null || d.total_minor !== null || d.reserved !== false || d.requires_revalidation !== true) return fail()
  const quoteCurrency = currency(d.currency)
  const lines = rows(d.lines).map(value => {
    const line = obj(value), p = product(line.product), quantity = num(line.quantity), subtotal = num(line.subtotal_minor)
    const sufficient = bool(line.stock_sufficient)
    if (quantity < 1 || quantity > 1000 || p.currency !== quoteCurrency || subtotal !== p.price_minor * quantity) return fail()
    if (p.available != null && sufficient !== (p.available >= quantity)) return fail()
    return { product: p, quantity, subtotal_minor: subtotal, stock_sufficient: sufficient }
  })
  const subtotal = num(d.subtotal_minor), sufficient = bool(d.stock_sufficient)
  if (!lines.length || lines.length > 20 || subtotal > 9_000_000_000_000 || subtotal !== lines.reduce((sum, line) => sum + line.subtotal_minor, 0)
    || sufficient !== lines.every(line => line.stock_sufficient)) return fail()
  return { lines, currency: quoteCurrency, subtotal_minor: subtotal, stock_sufficient: sufficient, observed_at: date(d.observed_at),
    shipping_minor: null, discount_minor: null, total_minor: null, reserved: false, requires_revalidation: true }
}

function cart(d: Record<string, unknown>): CartResult {
  const bounded = (v: unknown, min: number, max: number) => { const n = num(v); return n >= min && n <= max ? n : fail() }
  const items = rows(d.items).map(value => {
    const line = obj(value), p = product({ ...line, price_minor: line.unit_price_minor })
    const quantity = bounded(line.quantity, 1, 99), unit = bounded(line.unit_price_minor, 0, 9_000_000_000_000), total = num(line.line_total_minor)
    if (total !== unit * quantity) return fail()
    return { product_id: p.product_id, sku: p.sku, name: p.name, quantity, unit_price_minor: unit, currency: p.currency, line_total_minor: total, available_quantity: num(line.available_quantity), purchasable: bool(line.purchasable) }
  })
  const count = bounded(d.item_count, 0, 50), hasMore = bool(d.has_more), next = nullable(d.next_offset, value => bounded(value, 1, 49))
  if (items.length > 10 || items.length > count || new Set(items.map(i => i.product_id)).size !== items.length || hasMore !== (next !== null) || next !== null && (next >= count || next < items.length || !items.length)) return fail()
  return { cart_version: num(d.cart_version), item_count: count, items, currency: nullable(d.currency, currency), total_amount_minor: nullable(d.total_amount_minor, value => bounded(value, 0, 9_000_000_000_000)), has_more: hasMore, next_offset: next }
}

export const presentationBytes = (value: unknown): number => new TextEncoder().encode(JSON.stringify(value)).length
export function parsePresentation(value: unknown): Presentation | null {
  if (value == null) return null
  try {
    if (presentationBytes(value) > 32768) return null
    const p = obj(value)
    if (p.version !== 1) return null
    return { version: 1, blocks: rows(p.blocks).map(block), truncated: bool(p.truncated) }
  } catch { return null }
}
