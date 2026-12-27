import { uuid } from '../api/contracts'
import { CommerceError } from './api'
import type { CommerceApi, Page } from './api'
import { caseStates, parseAfterSaleProducts } from './aftersalesApi'
import type { AfterSaleProduct, AfterSaleView, CaseState, RefundState } from './aftersalesApi'

export type { RefundState } from './aftersalesApi'
export type RefundFilter = RefundState | 'attention' | 'all'
export type RefundFailure = NonNullable<AfterSaleView['failure_code']>
export interface ManagedRefund {
  refund_id: string; case_id: string; order_id: string; order_no: string; state: RefundState; case_status: CaseState; order_status: string; amount_minor: number; currency: 'CNY'
  submitted: boolean; provider_matches: boolean; failure_code: RefundFailure | null; created_at: string; updated_at: string; recheck_pending: boolean; next_recheck_at: string | null
  notification_pending: number; notification_failed: number; last_notification_at: string | null; needs_attention: boolean
  products?: AfterSaleProduct[]
}
export interface RefundRecheck {
  operation_id: string; client_request_id: string; refund_id: string; reason: string; status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  outcome: 'refunded' | 'unresolved' | 'failed' | 'cancelled' | 'superseded' | null; refund_state: RefundState | null
  observed_state: 'missing' | 'processing' | 'succeeded' | 'closed' | 'abnormal' | null; failure_code: RefundFailure | null
  created_at: string; started_at: string | null; finished_at: string | null
}
export interface RefundNotificationView {
  notification_id: string; status: 'pending' | 'done' | 'failed'; hint: 'succeeded' | 'closed' | 'abnormal'; attempts: number; failure_code: RefundFailure | null
  created_at: string; updated_at: string; next_attempt_at: string | null
}
export interface RefundReviewDetail { refund: ManagedRefund; rechecks: RefundRecheck[]; rechecks_has_more: boolean; notifications: RefundNotificationView[]; notifications_has_more: boolean }
export interface RecheckInput { client_request_id: string; reason: string }
export interface RefundReviewRecovery { refundId: string; input: RecheckInput }
const states = ['queued', 'processing', 'succeeded', 'review'] as const
const failures = ['REFUND_UNAVAILABLE', 'REFUND_VERIFICATION_FAILED', 'REFUND_REVIEW_REQUIRED', 'REFUND_STORAGE_UNAVAILABLE'] as const
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const obj = (v: unknown, keys: string[], optional: string[] = []): Record<string, unknown> => {
  if (!v || typeof v !== 'object' || Array.isArray(v) || Object.keys(v).some(key => !keys.includes(key) && !optional.includes(key)) || keys.some(key => !Object.hasOwn(v, key))) return invalid()
  return v as Record<string, unknown>
}
const str = (v: unknown, max: number): string => typeof v === 'string' && !!v.trim() && [...v].length <= max && !/\p{C}/u.test(v) ? v : invalid()
const date = (v: unknown): string => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(v) && Number.isFinite(Date.parse(v)) ? v : invalid()
const bool = (v: unknown): boolean => typeof v === 'boolean' ? v : invalid()
const int = (v: unknown, min = 0, max = Number.MAX_SAFE_INTEGER): number => typeof v === 'number' && Number.isSafeInteger(v) && v >= min && v <= max ? v : invalid()
const oneOf = <T extends string>(v: unknown, values: readonly T[]): T => typeof v === 'string' && values.includes(v as T) ? v as T : invalid()
const failure = (v: unknown) => v === null ? null : oneOf(v, failures)
const nullableDate = (v: unknown) => v === null ? null : date(v)
export const normalizeRecheckReason = (value: string): string | null => [...value].length <= 200 && !/\p{C}/u.test(value) && !!value.trim() ? value.trim().replace(/\s+/gu, ' ') : null
export function parseManagedRefund(value: unknown): ManagedRefund {
  const p = obj(value, ['refund_id', 'case_id', 'order_id', 'order_no', 'state', 'case_status', 'order_status', 'amount_minor', 'currency', 'submitted', 'provider_matches', 'failure_code', 'created_at', 'updated_at', 'recheck_pending', 'next_recheck_at', 'notification_pending', 'notification_failed', 'last_notification_at', 'needs_attention'], ['products'])
  const created_at = date(p.created_at), updated_at = date(p.updated_at)
  if (p.currency !== 'CNY' || Date.parse(updated_at) < Date.parse(created_at)) return invalid()
  return { refund_id: uuid(p.refund_id), case_id: uuid(p.case_id), order_id: uuid(p.order_id), order_no: str(p.order_no, 80), state: oneOf(p.state, states), case_status: oneOf(p.case_status, caseStates), order_status: str(p.order_status, 80), amount_minor: int(p.amount_minor, 1, 9e12), currency: 'CNY', submitted: bool(p.submitted), provider_matches: bool(p.provider_matches), failure_code: failure(p.failure_code), created_at, updated_at, recheck_pending: bool(p.recheck_pending), next_recheck_at: nullableDate(p.next_recheck_at), notification_pending: int(p.notification_pending), notification_failed: int(p.notification_failed), last_notification_at: nullableDate(p.last_notification_at), needs_attention: bool(p.needs_attention),
    ...('products' in p ? { products: parseAfterSaleProducts(p.products) } : {}) }
}
export function parseRefundRecheck(value: unknown): RefundRecheck {
  const p = obj(value, ['operation_id', 'client_request_id', 'refund_id', 'reason', 'status', 'outcome', 'refund_state', 'observed_state', 'failure_code', 'created_at', 'started_at', 'finished_at'])
  const reason = str(p.reason, 200)
  if (normalizeRecheckReason(reason) !== reason) return invalid()
  const status = oneOf(p.status, ['queued', 'running', 'succeeded', 'failed', 'cancelled'] as const)
  const outcome = p.outcome === null ? null : oneOf(p.outcome, ['refunded', 'unresolved', 'failed', 'cancelled', 'superseded'] as const)
  const created_at = date(p.created_at), started_at = nullableDate(p.started_at), finished_at = nullableDate(p.finished_at)
  const refund_state = p.refund_state === null ? null : oneOf(p.refund_state, states), observed_state = p.observed_state === null ? null : oneOf(p.observed_state, ['missing', 'processing', 'succeeded', 'closed', 'abnormal'] as const), failure_code = failure(p.failure_code)
  const active = status === 'queued' || status === 'running'
  if (active ? outcome !== null || finished_at !== null || refund_state !== null || observed_state !== null || failure_code !== null : outcome === null || finished_at === null) return invalid()
  if (status === 'queued' && started_at !== null || status === 'running' && started_at === null) return invalid()
  if (status === 'failed' && outcome !== 'failed' || status === 'cancelled' && outcome !== 'cancelled' || status === 'succeeded' && !['refunded', 'unresolved', 'superseded'].includes(outcome!)) return invalid()
  if (started_at && Date.parse(started_at) < Date.parse(created_at) || finished_at && Date.parse(finished_at) < Date.parse(started_at ?? created_at)) return invalid()
  return { operation_id: uuid(p.operation_id), client_request_id: uuid(p.client_request_id), refund_id: uuid(p.refund_id), reason, status, outcome, refund_state, observed_state, failure_code, created_at, started_at, finished_at }
}
export function parseRefundNotification(value: unknown): RefundNotificationView {
  const p = obj(value, ['notification_id', 'status', 'hint', 'attempts', 'failure_code', 'created_at', 'updated_at', 'next_attempt_at'])
  const status = oneOf(p.status, ['pending', 'done', 'failed'] as const), created_at = date(p.created_at), updated_at = date(p.updated_at), next_attempt_at = nullableDate(p.next_attempt_at)
  if (Date.parse(updated_at) < Date.parse(created_at) || status !== 'pending' && next_attempt_at !== null) return invalid()
  return { notification_id: uuid(p.notification_id), status, hint: oneOf(p.hint, ['succeeded', 'closed', 'abnormal'] as const), attempts: int(p.attempts, 0, 3), failure_code: failure(p.failure_code), created_at, updated_at, next_attempt_at }
}
export function parseRefundReviewPage(value: unknown): Page<ManagedRefund> {
  const p = obj(value, ['items', 'has_more', 'next_cursor'])
  if (!Array.isArray(p.items) || p.items.length > 20) return invalid()
  const items = p.items.map(parseManagedRefund), has_more = bool(p.has_more), next_cursor = p.next_cursor === null ? null : uuid(p.next_cursor)
  if (new Set(items.map(p => p.refund_id)).size !== items.length || has_more !== (next_cursor !== null) || has_more && (!items.length || items.at(-1)?.refund_id !== next_cursor)) return invalid()
  return { items, has_more, next_cursor }
}
export function parseRefundReviewDetail(value: unknown): RefundReviewDetail {
  const p = obj(value, ['refund', 'rechecks', 'rechecks_has_more', 'notifications', 'notifications_has_more']), refund = parseManagedRefund(p.refund)
  if (!Array.isArray(p.rechecks) || p.rechecks.length > 20 || !Array.isArray(p.notifications) || p.notifications.length > 20) return invalid()
  const rechecks = p.rechecks.map(parseRefundRecheck), notifications = p.notifications.map(parseRefundNotification), rechecks_has_more = bool(p.rechecks_has_more), notifications_has_more = bool(p.notifications_has_more)
  if (rechecks.some(r => r.refund_id !== refund.refund_id) || new Set(rechecks.map(r => r.operation_id)).size !== rechecks.length || new Set(notifications.map(n => n.notification_id)).size !== notifications.length || rechecks_has_more && rechecks.length !== 20 || notifications_has_more && notifications.length !== 20) return invalid()
  return { refund, rechecks, rechecks_has_more, notifications, notifications_has_more }
}
export function createRefundReviewApi(api: Pick<CommerceApi, 'request'>) {
  const request = <T,>(path: string, parse: (value: unknown) => T, signal?: AbortSignal, method = 'GET', body?: unknown) => api.request(path, parse, signal, method, body, undefined, 10000)
  const path = (id: string) => `/commerce/merchant/refunds/${uuid(id)}`
  const operation = (id: string, requestId: string, reason?: string) => (v: unknown) => { const p = parseRefundRecheck(v); return p.refund_id === id && p.client_request_id === requestId && (reason === undefined || p.reason === reason) ? p : invalid() }
  return {
    list: (state: RefundFilter = 'attention', cursor?: string | null, signal?: AbortSignal) => request(`/commerce/merchant/refunds?state=${oneOf(state, [...states, 'attention', 'all'] as const)}${cursor ? `&cursor=${uuid(cursor)}` : ''}`, v => {
      const result = parseRefundReviewPage(v); return state === 'all' || result.items.every(p => state === 'attention' ? p.needs_attention && p.state !== 'succeeded' : p.state === state) ? result : invalid()
    }, signal),
    detail: (id: string, signal?: AbortSignal) => request(path(id), v => { const p = parseRefundReviewDetail(v); return p.refund.refund_id === id ? p : invalid() }, signal),
    submit: (id: string, input: RecheckInput, signal?: AbortSignal) => {
      const reason = normalizeRecheckReason(input.reason)
      if (reason === null) return Promise.reject(new CommerceError(0, 'invalid'))
      const body = { client_request_id: uuid(input.client_request_id), reason }
      return request(`${path(id)}/rechecks`, operation(id, body.client_request_id, reason), signal, 'POST', body)
    },
    recheck: (id: string, requestId: string, signal?: AbortSignal) => request(`${path(id)}/rechecks/requests/${uuid(requestId)}`, operation(id, requestId), signal),
  }
}
export type RefundReviewApi = ReturnType<typeof createRefundReviewApi>
