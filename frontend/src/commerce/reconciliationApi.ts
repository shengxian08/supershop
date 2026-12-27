import { uuid } from '../api/contracts'
import { CommerceError } from './api'
import type { CommerceApi, Page } from './api'
import { normalizeRecheckReason } from './refundReviewApi'

export const billFailures = ['BILL_UNAVAILABLE', 'BILL_NOT_READY', 'BILL_VERIFICATION_FAILED', 'BILL_FORMAT_UNSUPPORTED', 'BILL_TOO_LARGE', 'BILL_SCOPE_CONFLICT', 'BILL_STORAGE_UNAVAILABLE', 'BILL_CONFLICT', 'BILL_CAPACITY', 'BILL_INVALID'] as const
export type BillFailure = typeof billFailures[number]
export interface ReconciliationConfig { enabled: boolean; min_bill_date: string; max_bill_date: string; timezone: 'Asia/Shanghai' }
export interface ReconciliationSummary {
  reconciliation_id: string; bill_date: string; state: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'; outcome: 'balanced' | 'differences' | 'incomplete' | 'no_statement' | null; failure_code: BillFailure | null
  created_at: string; started_at: string | null; finished_at: string | null; total_count: number; matched_count: number; difference_count: number; undated_local_count: number
  bill_payment_minor: number; bill_refund_minor: number; local_payment_minor: number; local_refund_minor: number; currency: 'CNY'
}
export interface ReconciliationDetail { report: ReconciliationSummary; client_request_id: string; reason: string; snapshot_at: string | null; sha256: string | null; channel_sha1: string | null }
export const issues = ['matched', 'missing_local', 'missing_channel', 'amount_mismatch', 'identity_mismatch', 'state_mismatch', 'date_mismatch', 'undated_local', 'unsupported_trade'] as const
export interface ReconciliationEntry {
  ordinal: number; kind: 'payment' | 'refund' | 'reversal'; issue: typeof issues[number]; trade_no: string; refund_no: string | null; order_no: string | null; payment_id: string | null; refund_id: string | null; order_id: string | null
  channel_amount_minor: number | null; local_amount_minor: number | null; channel_state: string | null; local_state: string | null; occurred_at: string | null; local_occurred_at: string | null; fee_minor: number | null
}
export interface ReconciliationInput { client_request_id: string; bill_date: string; reason: string }
export interface EntryPage { items: ReconciliationEntry[]; has_more: boolean; next_cursor: number | null }
export type EntryFilter = 'differences' | 'all'
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const obj = (v: unknown, keys: string[]): Record<string, unknown> => {
  if (!v || typeof v !== 'object' || Array.isArray(v) || Object.keys(v).length !== keys.length || keys.some(k => !Object.hasOwn(v, k))) return invalid()
  return v as Record<string, unknown>
}
const str = (v: unknown, max = 100): string => typeof v === 'string' && !!v.trim() && [...v].length <= max && !/\p{C}/u.test(v) ? v : invalid()
const int = (v: unknown, min = 0): number => typeof v === 'number' && Number.isSafeInteger(v) && v >= min ? v : invalid()
const bool = (v: unknown): boolean => typeof v === 'boolean' ? v : invalid()
const oneOf = <T extends string>(v: unknown, values: readonly T[]): T => typeof v === 'string' && values.includes(v as T) ? v as T : invalid()
const nullable = <T,>(v: unknown, parse: (value: unknown) => T) => v === null ? null : parse(v)
const date = (v: unknown): string => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v) && Number.isFinite(Date.parse(v)) && new Date(v).toISOString().slice(0, 10) === v ? v : invalid()
const time = (v: unknown): string => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(v) && Number.isFinite(Date.parse(v)) && date(v.slice(0, 10)) ? v : invalid()
export function parseReconciliationConfig(value: unknown): ReconciliationConfig {
  const p = obj(value, ['enabled', 'min_bill_date', 'max_bill_date', 'timezone']), min_bill_date = date(p.min_bill_date), max_bill_date = date(p.max_bill_date)
  if (p.timezone !== 'Asia/Shanghai' || min_bill_date > max_bill_date) return invalid()
  return { enabled: bool(p.enabled), min_bill_date, max_bill_date, timezone: 'Asia/Shanghai' }
}
export function parseReconciliationSummary(value: unknown): ReconciliationSummary {
  const p = obj(value, ['reconciliation_id', 'bill_date', 'state', 'outcome', 'failure_code', 'created_at', 'started_at', 'finished_at', 'total_count', 'matched_count', 'difference_count', 'undated_local_count', 'bill_payment_minor', 'bill_refund_minor', 'local_payment_minor', 'local_refund_minor', 'currency'])
  const state = oneOf(p.state, ['queued', 'running', 'succeeded', 'failed', 'cancelled'] as const), outcome = nullable(p.outcome, v => oneOf(v, ['balanced', 'differences', 'incomplete', 'no_statement'] as const))
  const failure_code = nullable(p.failure_code, v => oneOf(v, billFailures)), created_at = time(p.created_at), started_at = nullable(p.started_at, time), finished_at = nullable(p.finished_at, time)
  const total_count = int(p.total_count), matched_count = int(p.matched_count), difference_count = int(p.difference_count), undated_local_count = int(p.undated_local_count)
  const bill_payment_minor = int(p.bill_payment_minor), bill_refund_minor = int(p.bill_refund_minor), local_payment_minor = int(p.local_payment_minor), local_refund_minor = int(p.local_refund_minor)
  if (p.currency !== 'CNY' || total_count !== matched_count + difference_count + undated_local_count || total_count > 40000) return invalid()
  if (state === 'succeeded' ? outcome === null || finished_at === null || failure_code !== null : outcome !== null || total_count !== 0 || bill_payment_minor !== 0 || bill_refund_minor !== 0 || local_payment_minor !== 0 || local_refund_minor !== 0) return invalid()
  if (state === 'queued' && started_at !== null || state === 'running' && started_at === null || ['queued', 'running'].includes(state) && (finished_at !== null || failure_code !== null) || ['failed', 'cancelled'].includes(state) && finished_at === null) return invalid()
  if (started_at && Date.parse(started_at) < Date.parse(created_at) || finished_at && Date.parse(finished_at) < Date.parse(started_at ?? created_at)) return invalid()
  if (outcome === 'differences' && !difference_count || outcome === 'incomplete' && (difference_count !== 0 || !undated_local_count) || (outcome === 'balanced' || outcome === 'no_statement') && (difference_count !== 0 || undated_local_count !== 0) || outcome === 'no_statement' && total_count !== 0) return invalid()
  return { reconciliation_id: uuid(p.reconciliation_id), bill_date: date(p.bill_date), state, outcome, failure_code, created_at, started_at, finished_at, total_count, matched_count, difference_count, undated_local_count, bill_payment_minor, bill_refund_minor, local_payment_minor, local_refund_minor, currency: 'CNY' }
}
export function parseReconciliationDetail(value: unknown): ReconciliationDetail {
  const p = obj(value, ['report', 'client_request_id', 'reason', 'snapshot_at', 'sha256', 'channel_sha1']), report = parseReconciliationSummary(p.report), reason = str(p.reason, 200)
  const snapshot_at = nullable(p.snapshot_at, time), hash = (v: unknown, length: number) => typeof v === 'string' && new RegExp(`^[0-9a-f]{${length}}$`).test(v) ? v : invalid()
  const sha256 = nullable(p.sha256, v => hash(v, 64)), channel_sha1 = nullable(p.channel_sha1, v => hash(v, 40))
  if (normalizeRecheckReason(reason) !== reason || report.state === 'succeeded' && snapshot_at === null || report.state !== 'succeeded' && (snapshot_at !== null || sha256 !== null || channel_sha1 !== null) || (sha256 === null) !== (channel_sha1 === null)) return invalid()
  return { report, client_request_id: uuid(p.client_request_id), reason, snapshot_at, sha256, channel_sha1 }
}
export function parseReconciliationEntry(value: unknown): ReconciliationEntry {
  const p = obj(value, ['ordinal', 'kind', 'issue', 'trade_no', 'refund_no', 'order_no', 'payment_id', 'refund_id', 'order_id', 'channel_amount_minor', 'local_amount_minor', 'channel_state', 'local_state', 'occurred_at', 'local_occurred_at', 'fee_minor'])
  const entry: ReconciliationEntry = { ordinal: int(p.ordinal, 1), kind: oneOf(p.kind, ['payment', 'refund', 'reversal'] as const), issue: oneOf(p.issue, issues), trade_no: str(p.trade_no, 128), refund_no: nullable(p.refund_no, v => str(v, 128)), order_no: nullable(p.order_no, v => str(v, 80)), payment_id: nullable(p.payment_id, uuid), refund_id: nullable(p.refund_id, uuid), order_id: nullable(p.order_id, uuid), channel_amount_minor: nullable(p.channel_amount_minor, int), local_amount_minor: nullable(p.local_amount_minor, int), channel_state: nullable(p.channel_state, str), local_state: nullable(p.local_state, str), occurred_at: nullable(p.occurred_at, time), local_occurred_at: nullable(p.local_occurred_at, time), fee_minor: nullable(p.fee_minor, v => int(v, -Number.MAX_SAFE_INTEGER)) }
  if (entry.issue === 'missing_local' && (entry.payment_id || entry.refund_id || entry.order_id || entry.order_no || entry.local_amount_minor !== null || entry.local_state !== null || entry.local_occurred_at !== null)) return invalid()
  return entry
}
export function parseReconciliationPage(value: unknown): Page<ReconciliationSummary> {
  const p = obj(value, ['items', 'has_more', 'next_cursor'])
  if (!Array.isArray(p.items) || p.items.length > 20) return invalid()
  const items = p.items.map(parseReconciliationSummary), has_more = bool(p.has_more), next_cursor = nullable(p.next_cursor, uuid)
  if (new Set(items.map(r => r.reconciliation_id)).size !== items.length || has_more !== (next_cursor !== null) || has_more && items.at(-1)?.reconciliation_id !== next_cursor) return invalid()
  return { items, has_more, next_cursor }
}
export function parseEntryPage(value: unknown): EntryPage {
  const p = obj(value, ['items', 'has_more', 'next_cursor'])
  if (!Array.isArray(p.items) || p.items.length > 20) return invalid()
  const items = p.items.map(parseReconciliationEntry), has_more = bool(p.has_more), next_cursor = nullable(p.next_cursor, v => int(v, 1))
  if (items.some((e, i) => i > 0 && e.ordinal <= items[i - 1].ordinal) || has_more !== (next_cursor !== null) || has_more && items.at(-1)?.ordinal !== next_cursor) return invalid()
  return { items, has_more, next_cursor }
}
export function createReconciliationApi(api: Pick<CommerceApi, 'request'>) {
  const base = '/commerce/merchant/reconciliations'
  const request = <T,>(path: string, parse: (v: unknown) => T, signal?: AbortSignal, method = 'GET', body?: unknown) => api.request(path, parse, signal, method, body, undefined, 10000)
  return {
    config: (signal?: AbortSignal) => request(`${base}/config`, parseReconciliationConfig, signal),
    list: (cursor?: string | null, signal?: AbortSignal) => request(`${base}${cursor ? `?cursor=${uuid(cursor)}` : ''}`, parseReconciliationPage, signal),
    detail: (id: string, signal?: AbortSignal) => request(`${base}/${uuid(id)}`, v => { const d = parseReconciliationDetail(v); return d.report.reconciliation_id === id ? d : invalid() }, signal),
    recover: (id: string, signal?: AbortSignal) => request(`${base}/requests/${uuid(id)}`, v => { const d = parseReconciliationDetail(v); return d.client_request_id === id ? d : invalid() }, signal),
    submit: (input: ReconciliationInput, signal?: AbortSignal) => {
      const reason = normalizeRecheckReason(input.reason)
      if (reason === null) return Promise.reject(new CommerceError(0, 'invalid'))
      const body = { client_request_id: uuid(input.client_request_id), bill_date: date(input.bill_date), reason }
      return request(base, v => { const d = parseReconciliationDetail(v); return d.client_request_id === body.client_request_id && d.report.bill_date === body.bill_date && d.reason === reason ? d : invalid() }, signal, 'POST', body)
    },
    entries: (id: string, filter: EntryFilter = 'differences', cursor?: number | null, signal?: AbortSignal) => request(`${base}/${uuid(id)}/entries?filter=${oneOf(filter, ['differences', 'all'])}${cursor ? `&cursor=${int(cursor, 1)}` : ''}`, v => { const p = parseEntryPage(v); return p.items.every(e => e.ordinal > (cursor ?? 0) && (filter === 'all' || e.issue !== 'matched')) ? p : invalid() }, signal),
  }
}
export type ReconciliationApi = ReturnType<typeof createReconciliationApi>
