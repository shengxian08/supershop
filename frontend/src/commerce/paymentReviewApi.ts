import { uuid } from '../api/contracts'
import { CommerceError } from './api'
import type { CommerceApi, Page } from './api'
import type { PaymentView } from './paymentApi'
import { parseAfterSaleProducts, type AfterSaleProduct } from './aftersalesApi'

export type PaymentState = PaymentView['state']
export type PaymentFilter = PaymentState | 'all'
export type PaymentFailure = NonNullable<PaymentView['failure_code']>
export interface ManagedPayment {
  payment_id: string; order_id: string; order_no: string; state: PaymentState; order_status: string; amount_minor: number; currency: 'CNY'
  reservation_status: 'held' | 'released' | 'consumed'; transaction_id: string | null; created_at: string; expires_at: string; updated_at: string
  failure_code: PaymentFailure | null; submitted: boolean; cancel_requested: boolean; provider_matches: boolean; recheck_pending: boolean; next_recheck_at: string | null
  products?: AfterSaleProduct[]
}
export interface PaymentRecheck {
  operation_id: string; client_request_id: string; payment_id: string; reason: string; status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  outcome: 'paid' | 'closed' | 'unresolved' | 'failed' | 'cancelled' | 'superseded' | null; payment_state: PaymentState | null
  observed_state: 'missing' | 'open' | 'processing' | 'paid' | 'closed' | 'review' | null; failure_code: PaymentFailure | null
  created_at: string; started_at: string | null; finished_at: string | null
}
export interface PaymentReviewDetail { payment: ManagedPayment; rechecks: PaymentRecheck[] }
export interface RecheckInput { client_request_id: string; reason: string }
export interface PaymentReviewRecovery { paymentId: string; input: RecheckInput }
const states = ['creating', 'open', 'processing', 'paid', 'expired', 'review'] as const
const failures = ['PAYMENT_UNAVAILABLE', 'PAYMENT_NOT_FOUND', 'PAYMENT_CONFLICT', 'PAYMENT_INVALID', 'PAYMENT_AMOUNT_UNSUPPORTED', 'PAYMENT_VERIFICATION_FAILED', 'PAYMENT_REVIEW_REQUIRED', 'PAYMENT_STORAGE_UNAVAILABLE'] as const
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const obj = (v: unknown, keys: string[], optional: string[] = []): Record<string, unknown> => {
  if (!v || typeof v !== 'object' || Array.isArray(v) || Object.keys(v).some(key => !keys.includes(key) && !optional.includes(key)) || keys.some(key => !Object.hasOwn(v, key))) return invalid()
  return v as Record<string, unknown>
}
const str = (v: unknown, max: number): string => typeof v === 'string' && !!v.trim() && [...v].length <= max && !/\p{C}/u.test(v) ? v : invalid()
const date = (v: unknown): string => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T/.test(v) && Number.isFinite(Date.parse(v)) ? v : invalid()
const bool = (v: unknown): boolean => typeof v === 'boolean' ? v : invalid()
const oneOf = <T extends string>(v: unknown, values: readonly T[]): T => typeof v === 'string' && values.includes(v as T) ? v as T : invalid()
const failure = (v: unknown) => v === null ? null : oneOf(v, failures)
export const normalizeRecheckReason = (value: string): string | null => [...value].length <= 200 && !/\p{C}/u.test(value) && !!value.trim() ? value.trim().replace(/\s+/gu, ' ') : null
export function parseManagedPayment(value: unknown): ManagedPayment {
  const p = obj(value, ['payment_id', 'order_id', 'order_no', 'state', 'order_status', 'amount_minor', 'currency', 'reservation_status', 'transaction_id', 'created_at', 'expires_at', 'updated_at', 'failure_code', 'submitted', 'cancel_requested', 'provider_matches', 'recheck_pending', 'next_recheck_at'], ['products'])
  if (p.currency !== 'CNY' || typeof p.amount_minor !== 'number' || !Number.isSafeInteger(p.amount_minor) || p.amount_minor <= 0 || p.amount_minor > 9e12) return invalid()
  const created_at = date(p.created_at), expires_at = date(p.expires_at), updated_at = date(p.updated_at)
  if (Date.parse(updated_at) < Date.parse(created_at) || Date.parse(expires_at) < Date.parse(created_at)) return invalid()
  // Review is an anomaly surface: do not infer settlement from order or stock state.
  return { payment_id: uuid(p.payment_id), order_id: uuid(p.order_id), order_no: str(p.order_no, 80), state: oneOf(p.state, states), order_status: str(p.order_status, 80), amount_minor: p.amount_minor, currency: 'CNY',
    reservation_status: oneOf(p.reservation_status, ['held', 'released', 'consumed'] as const), transaction_id: p.transaction_id === null ? null : str(p.transaction_id, 200), created_at, expires_at, updated_at,
    failure_code: failure(p.failure_code), submitted: bool(p.submitted), cancel_requested: bool(p.cancel_requested), provider_matches: bool(p.provider_matches), recheck_pending: bool(p.recheck_pending), next_recheck_at: p.next_recheck_at === null ? null : date(p.next_recheck_at),
    ...('products' in p ? { products: parseAfterSaleProducts(p.products) } : {}) }
}
export function parsePaymentRecheck(value: unknown): PaymentRecheck {
  const p = obj(value, ['operation_id', 'client_request_id', 'payment_id', 'reason', 'status', 'outcome', 'payment_state', 'observed_state', 'failure_code', 'created_at', 'started_at', 'finished_at'])
  const reason = str(p.reason, 200)
  if (normalizeRecheckReason(reason) !== reason) return invalid()
  const status = oneOf(p.status, ['queued', 'running', 'succeeded', 'failed', 'cancelled'] as const)
  const outcome = p.outcome === null ? null : oneOf(p.outcome, ['paid', 'closed', 'unresolved', 'failed', 'cancelled', 'superseded'] as const)
  const created_at = date(p.created_at), started_at = p.started_at === null ? null : date(p.started_at), finished_at = p.finished_at === null ? null : date(p.finished_at)
  const active = status === 'queued' || status === 'running'
  if (active ? outcome !== null || finished_at !== null : outcome === null || finished_at === null) return invalid()
  if (status === 'running' && started_at === null) return invalid()
  if (status === 'failed' && outcome !== 'failed' || status === 'cancelled' && outcome !== 'cancelled' || status === 'succeeded' && !['paid', 'closed', 'unresolved', 'superseded'].includes(outcome!)) return invalid()
  if (started_at && Date.parse(started_at) < Date.parse(created_at) || finished_at && Date.parse(finished_at) < Date.parse(started_at ?? created_at)) return invalid()
  return { operation_id: uuid(p.operation_id), client_request_id: uuid(p.client_request_id), payment_id: uuid(p.payment_id), reason, status, outcome,
    payment_state: p.payment_state === null ? null : oneOf(p.payment_state, states), observed_state: p.observed_state === null ? null : oneOf(p.observed_state, ['missing', 'open', 'processing', 'paid', 'closed', 'review'] as const), failure_code: failure(p.failure_code), created_at, started_at, finished_at }
}
export function parsePaymentReviewPage(value: unknown): Page<ManagedPayment> {
  const p = obj(value, ['items', 'has_more', 'next_cursor'])
  if (!Array.isArray(p.items) || p.items.length > 20) return invalid()
  const items = p.items.map(parseManagedPayment), has_more = bool(p.has_more), next_cursor = p.next_cursor === null ? null : uuid(p.next_cursor)
  if (new Set(items.map(p => p.payment_id)).size !== items.length || has_more !== (next_cursor !== null) || has_more && (!items.length || items.at(-1)?.payment_id !== next_cursor)) return invalid()
  return { items, has_more, next_cursor }
}
export function parsePaymentReviewDetail(value: unknown): PaymentReviewDetail {
  const p = obj(value, ['payment', 'rechecks']), payment = parseManagedPayment(p.payment)
  if (!Array.isArray(p.rechecks) || p.rechecks.length > 20) return invalid()
  const rechecks = p.rechecks.map(parsePaymentRecheck)
  if (rechecks.some(r => r.payment_id !== payment.payment_id) || new Set(rechecks.map(r => r.operation_id)).size !== rechecks.length) return invalid()
  return { payment, rechecks }
}
export function createPaymentReviewApi(api: Pick<CommerceApi, 'request'>) {
  const request = <T,>(path: string, parse: (value: unknown) => T, signal?: AbortSignal, method = 'GET', body?: unknown) => api.request(path, parse, signal, method, body, undefined, 10000)
  const path = (id: string) => `/commerce/merchant/payments/${uuid(id)}`
  const operation = (id: string, requestId: string, reason?: string) => (v: unknown) => { const p = parsePaymentRecheck(v); return p.payment_id === id && p.client_request_id === requestId && (reason === undefined || p.reason === reason) ? p : invalid() }
  return {
    list: (state: PaymentFilter = 'review', cursor?: string | null, signal?: AbortSignal) => request(`/commerce/merchant/payments?state=${oneOf(state, [...states, 'all'] as const)}${cursor ? `&cursor=${uuid(cursor)}` : ''}`, v => {
      const result = parsePaymentReviewPage(v); return state === 'all' || result.items.every(p => p.state === state) ? result : invalid()
    }, signal),
    detail: (id: string, signal?: AbortSignal) => request(path(id), v => { const p = parsePaymentReviewDetail(v); return p.payment.payment_id === id ? p : invalid() }, signal),
    submit: (id: string, input: RecheckInput, signal?: AbortSignal) => {
      const reason = normalizeRecheckReason(input.reason)
      if (reason === null) return Promise.reject(new CommerceError(0, 'invalid'))
      const body = { client_request_id: uuid(input.client_request_id), reason }
      return request(`${path(id)}/rechecks`, operation(id, body.client_request_id, reason), signal, 'POST', body)
    },
    recheck: (id: string, requestId: string, signal?: AbortSignal) => request(`${path(id)}/rechecks/${uuid(requestId)}`, operation(id, requestId), signal),
  }
}
export type PaymentReviewApi = ReturnType<typeof createPaymentReviewApi>
