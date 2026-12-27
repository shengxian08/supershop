import { uuid } from '../api/contracts'
import { CommerceError, parseImages } from './api'
import type { CommerceApi, Page, ProductImage } from './api'
import type { PurchaseLine, PurchaseOrder } from './purchasingApi'

export const caseStates = ['requested', 'return_required', 'return_in_transit', 'refund_queued', 'refund_processing', 'refunded', 'rejected', 'withdrawn', 'review'] as const
export type CaseState = typeof caseStates[number]
export type RefundState = 'queued' | 'processing' | 'succeeded' | 'review'
export type AfterSaleAction = 'approve' | 'reject' | 'accept_return' | 'withdraw' | 'ship_return' | 'resume_refund'
export interface AfterSaleInput { client_request_id: string; reason: string }
export interface AfterSaleActionInput { client_request_id: string; expected_version: number; action: AfterSaleAction; note?: string; return_instructions?: string; carrier?: string; tracking_no?: string; restock?: boolean }
export interface AfterSaleProduct { product_id: string; sku: string; name: string; quantity: number; images: ProductImage[] }
export interface AfterSaleSummary { case_id: string; order_id: string; order_no: string; status: CaseState; amount_minor: number; currency: 'CNY'; refund_state: RefundState | null; version: number; created_at: string; updated_at: string; products?: AfterSaleProduct[]; cancelled_before_dispatch?: boolean }
export interface AfterSaleView extends AfterSaleSummary { order_status: PurchaseOrder['status']; reason: string; return_required: boolean; return_instructions: string | null; carrier: string | null; tracking_no: string | null; merchant_note: string | null; restocked: boolean; refund_id: string | null; failure_code: 'REFUND_UNAVAILABLE' | 'REFUND_VERIFICATION_FAILED' | 'REFUND_REVIEW_REQUIRED' | 'REFUND_STORAGE_UNAVAILABLE' | null; items: PurchaseLine[] }
export interface AfterSaleEvent { event_id: string; action: string; actor_role: 'customer' | 'merchant' | 'system'; note: string | null; occurred_at: string }
export interface AfterSaleDetail { case: AfterSaleView; events: AfterSaleEvent[] }
export interface AfterSaleReceipt { client_request_id: string; case_id: string; action: AfterSaleAction | 'create'; version: number; result: AfterSaleDetail }
export interface AfterSaleRecovery { endpoint: string; orderId?: string; caseId?: string; merchant: boolean; action: AfterSaleReceipt['action']; body: AfterSaleInput | AfterSaleActionInput }
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const obj = (v: unknown, keys: readonly string[], optional: readonly string[] = []): Record<string, unknown> => {
  if (!v || typeof v !== 'object' || Array.isArray(v) || Object.keys(v).some(k => !keys.includes(k) && !optional.includes(k)) || keys.some(k => !Object.hasOwn(v, k))) return invalid()
  return v as Record<string, unknown>
}
const str = (v: unknown, max: number): string => typeof v === 'string' && !!v.trim() && [...v].length <= max && !/\p{C}/u.test(v) ? v : invalid()
const date = (v: unknown): string => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(v) && Number.isFinite(Date.parse(v)) ? v : invalid()
const int = (v: unknown, min = 1, max = 9e12): number => typeof v === 'number' && Number.isSafeInteger(v) && v >= min && v <= max ? v : invalid()
const bool = (v: unknown): boolean => typeof v === 'boolean' ? v : invalid()
const oneOf = <T extends string>(v: unknown, values: readonly T[]): T => typeof v === 'string' && values.includes(v as T) ? v as T : invalid()
const nullable = <T,>(v: unknown, parse: (v: unknown) => T) => v === null ? null : parse(v)
export const normalizeAfterSaleText = (v: string, max = 500): string | null => [...v].length <= max && !/\p{C}/u.test(v) && !!v.trim() ? v.trim().replace(/\s+/gu, ' ') : null
const clean = (v: unknown, max: number) => { const s = str(v, max); return normalizeAfterSaleText(s, max) === s ? s : invalid() }
const summaryKeys = ['case_id', 'order_id', 'order_no', 'status', 'amount_minor', 'currency', 'refund_state', 'version', 'created_at', 'updated_at']
const actions = ['create', 'approve', 'reject', 'accept_return', 'withdraw', 'ship_return', 'resume_refund'] as const
export function parseAfterSaleProducts(value: unknown): AfterSaleProduct[] {
  if (!Array.isArray(value) || value.length > 50) return invalid()
  const products = value.map(raw => {
    const p = obj(raw, ['product_id', 'sku', 'name', 'quantity', 'images'])
    return { product_id: uuid(p.product_id), sku: str(p.sku, 64), name: str(p.name, 200), quantity: int(p.quantity, 1, 99), images: parseImages(p.images) }
  })
  if (new Set(products.map(p => p.product_id)).size !== products.length) return invalid()
  return products
}
function summary(p: Record<string, unknown>): AfterSaleSummary {
  const created_at = date(p.created_at), updated_at = date(p.updated_at), status = oneOf(p.status, caseStates), refund_state = nullable(p.refund_state, v => oneOf(v, ['queued', 'processing', 'succeeded', 'review'] as const))
  const expected: Partial<Record<CaseState, RefundState>> = { refund_queued: 'queued', refund_processing: 'processing', refunded: 'succeeded', review: 'review' }
  if (p.currency !== 'CNY' || Date.parse(updated_at) < Date.parse(created_at) || refund_state !== (expected[status] ?? null)) return invalid()
  return { case_id: uuid(p.case_id), order_id: uuid(p.order_id), order_no: str(p.order_no, 80), status, amount_minor: int(p.amount_minor), currency: 'CNY', refund_state, version: int(p.version), created_at, updated_at,
    ...('cancelled_before_dispatch' in p ? { cancelled_before_dispatch: bool(p.cancelled_before_dispatch) } : {}),
    ...('products' in p ? { products: parseAfterSaleProducts(p.products) } : {}) }
}
export function parseAfterSalePage(v: unknown): Page<AfterSaleSummary> {
  const p = obj(v, ['items', 'has_more', 'next_cursor'])
  if (!Array.isArray(p.items) || p.items.length > 20) return invalid()
  const items = p.items.map(v => summary(obj(v, summaryKeys, ['products', 'cancelled_before_dispatch']))), has_more = bool(p.has_more), next_cursor = nullable(p.next_cursor, uuid)
  if (new Set(items.map(v => v.case_id)).size !== items.length || has_more !== (next_cursor !== null) || has_more && items.at(-1)?.case_id !== next_cursor) return invalid()
  return { items, has_more, next_cursor }
}
export function parseAfterSaleDetail(v: unknown): AfterSaleDetail {
  const raw = obj(v, ['case', 'events']), p = obj(raw.case, [...summaryKeys, 'order_status', 'reason', 'return_required', 'return_instructions', 'carrier', 'tracking_no', 'merchant_note', 'restocked', 'refund_id', 'failure_code', 'items'], ['products', 'cancelled_before_dispatch'])
  const base = summary(p)
  if (!Array.isArray(p.items) || !p.items.length || p.items.length > 50 || !Array.isArray(raw.events) || raw.events.length > 20) return invalid()
  const items = p.items.map(value => {
    const l = obj(value, ['product_id', 'sku', 'name', 'quantity', 'unit_price_minor', 'line_total_minor', 'currency'], ['images'])
    const quantity = int(l.quantity, 1, 99), unit_price_minor = int(l.unit_price_minor, 0), line_total_minor = int(l.line_total_minor, 0)
    if (l.currency !== 'CNY' || quantity * unit_price_minor !== line_total_minor) return invalid()
    return { product_id: uuid(l.product_id), sku: str(l.sku, 64), name: str(l.name, 200), quantity, unit_price_minor, line_total_minor, currency: 'CNY', ...('images' in l ? { images: parseImages(l.images) } : {}) }
  })
  if (new Set(items.map(i => i.product_id)).size !== items.length || items.reduce((s, i) => s + i.line_total_minor, 0) !== base.amount_minor) return invalid()
  if (base.products?.length && (base.products.length !== items.length || base.products.some(p => !items.some(i => i.product_id === p.product_id && i.sku === p.sku && i.name === p.name && i.quantity === p.quantity)))) return invalid()
  const result: AfterSaleView = { ...base, order_status: oneOf(p.order_status, ['pending_payment', 'paid', 'processing', 'shipped', 'delivered', 'cancelled', 'refund_pending', 'refunded'] as const), reason: clean(p.reason, 500), return_required: bool(p.return_required), return_instructions: nullable(p.return_instructions, v => clean(v, 1000)), carrier: nullable(p.carrier, v => clean(v, 100)), tracking_no: nullable(p.tracking_no, v => { const s = str(v, 100); return /^[A-Za-z0-9-]{1,100}$/.test(s) ? s : invalid() }), merchant_note: nullable(p.merchant_note, v => clean(v, 500)), restocked: bool(p.restocked), refund_id: nullable(p.refund_id, uuid), failure_code: nullable(p.failure_code, v => oneOf(v, ['REFUND_UNAVAILABLE', 'REFUND_VERIFICATION_FAILED', 'REFUND_REVIEW_REQUIRED', 'REFUND_STORAGE_UNAVAILABLE'] as const)), items }
  if ((result.refund_id !== null) !== (result.refund_state !== null) || (result.carrier === null) !== (result.tracking_no === null) || result.status === 'refunded' && result.order_status !== 'refunded' || ['refund_queued', 'refund_processing', 'review'].includes(result.status) && result.order_status !== 'refund_pending') return invalid()
  if (['return_required', 'return_in_transit'].includes(result.status) && (!result.return_required || !result.return_instructions) || result.status === 'return_in_transit' && !result.tracking_no) return invalid()
  const events = raw.events.map(value => { const e = obj(value, ['event_id', 'action', 'actor_role', 'note', 'occurred_at']); return { event_id: uuid(e.event_id), action: oneOf(e.action, [...actions, 'refund_processing', 'refund_succeeded', 'refund_review'] as const), actor_role: oneOf(e.actor_role, ['customer', 'merchant', 'system'] as const), note: nullable(e.note, v => clean(v, 500)), occurred_at: date(e.occurred_at) } })
  if (new Set(events.map(e => e.event_id)).size !== events.length || events.some(e => Date.parse(e.occurred_at) < Date.parse(result.created_at) || Date.parse(e.occurred_at) > Date.parse(result.updated_at))) return invalid()
  return { case: result, events }
}
export function parseAfterSaleReceipt(v: unknown): AfterSaleReceipt {
  const p = obj(v, ['client_request_id', 'case_id', 'action', 'version', 'result']), result = parseAfterSaleDetail(p.result), case_id = uuid(p.case_id), version = int(p.version)
  if (case_id !== result.case.case_id || version !== result.case.version) return invalid()
  return { client_request_id: uuid(p.client_request_id), case_id, action: oneOf(p.action, actions), version, result }
}
function actionInput(input: AfterSaleActionInput): AfterSaleActionInput {
  const action = oneOf(input.action, actions.filter(a => a !== 'create')), allowed: string[] = { approve: ['note', 'return_instructions'], reject: ['note'], accept_return: ['note', 'restock'], withdraw: [], ship_return: ['carrier', 'tracking_no'], resume_refund: ['note'] }[action]
  if (Object.keys(input).some(k => !['client_request_id', 'expected_version', 'action', ...allowed].includes(k))) return invalid()
  const required = allowed.filter(k => k !== 'return_instructions')
  if (required.some(k => !Object.hasOwn(input, k))) return invalid()
  return { client_request_id: uuid(input.client_request_id), expected_version: int(input.expected_version), action,
    ...(allowed.includes('note') ? { note: clean(input.note, 500) } : {}),
    ...(Object.hasOwn(input, 'return_instructions') ? { return_instructions: clean(input.return_instructions, 1000) } : {}),
    ...(action === 'accept_return' ? { restock: bool(input.restock) } : {}),
    ...(action === 'ship_return' ? { carrier: clean(input.carrier, 100), tracking_no: /^[A-Za-z0-9-]{1,100}$/.test(input.tracking_no ?? '') ? input.tracking_no! : invalid() } : {}) }
}
export function createAftersalesApi(api: Pick<CommerceApi, 'request'>) {
  const request = <T,>(path: string, parse: (v: unknown) => T, signal?: AbortSignal, method = 'GET', body?: unknown) => api.request(path, parse, signal, method, body, undefined, 10000)
  const path = (merchant: boolean) => `/commerce/${merchant ? 'merchant/' : ''}aftersales`
  const bound = (pending: AfterSaleRecovery) => (v: unknown) => {
    const r = parseAfterSaleReceipt(v)
    if (r.client_request_id !== pending.body.client_request_id || r.action !== pending.action || pending.caseId && pending.caseId !== r.case_id || pending.orderId && pending.orderId !== r.result.case.order_id || 'reason' in pending.body && pending.body.reason !== r.result.case.reason || 'expected_version' in pending.body && r.version !== pending.body.expected_version + 1) return invalid()
    const c = r.result.case, body = pending.body
    if ('action' in body) {
      const status: Record<AfterSaleAction, CaseState[]> = { approve: ['return_required', 'refund_queued'], reject: ['rejected'], withdraw: ['withdrawn'], ship_return: ['return_in_transit'], accept_return: ['refund_queued'], resume_refund: ['refund_queued'] }
      if (!status[body.action].includes(c.status) || body.note !== undefined && body.note !== c.merchant_note || body.return_instructions !== undefined && body.return_instructions !== c.return_instructions || body.carrier !== undefined && (body.carrier !== c.carrier || body.tracking_no !== c.tracking_no) || body.restock !== undefined && body.restock !== c.restocked) return invalid()
    } else if (c.status !== 'requested') return invalid()
    return r
  }
  return {
    list: (merchant: boolean, cursor?: string | null, signal?: AbortSignal) => request(`${path(merchant)}${cursor ? `?cursor=${uuid(cursor)}` : ''}`, parseAfterSalePage, signal),
    detail: (id: string, merchant: boolean, signal?: AbortSignal) => request(`${path(merchant)}/${uuid(id)}`, v => { const d = parseAfterSaleDetail(v); return d.case.case_id === id ? d : invalid() }, signal),
    creation: (orderId: string, input: AfterSaleInput): AfterSaleRecovery => { const reason = normalizeAfterSaleText(input.reason); if (!reason) return invalid(); return { endpoint: `/commerce/orders/${uuid(orderId)}/aftersales`, orderId, merchant: false, action: 'create', body: { client_request_id: uuid(input.client_request_id), reason } } },
    action: (caseId: string, merchant: boolean, input: AfterSaleActionInput): AfterSaleRecovery => ({ endpoint: `${path(merchant)}/${uuid(caseId)}/actions`, caseId, merchant, action: input.action, body: actionInput(input) }),
    submit: (pending: AfterSaleRecovery, signal?: AbortSignal) => request(pending.endpoint, bound(pending), signal, 'POST', pending.body),
    recover: (pending: AfterSaleRecovery, signal?: AbortSignal) => request(`/commerce/aftersales/requests/${uuid(pending.body.client_request_id)}`, bound(pending), signal),
  }
}
export type AftersalesApi = ReturnType<typeof createAftersalesApi>
