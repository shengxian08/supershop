import { uuid } from '../api/contracts'
import { CommerceError } from './api'
import type { CommerceApi } from './api'
import { normalizeAfterSaleText } from './aftersalesApi'
import { parseReconciliationEntry } from './reconciliationApi'
import type { ReconciliationEntry } from './reconciliationApi'

export type BillReviewState = 'unreviewed' | 'in_progress' | 'recorded'
export type BillReviewAction = 'begin' | 'record' | 'reopen' | 'note'
export type BillReviewFilter = 'attention' | 'recorded' | 'all'
export interface BillReviewTarget { reportId: string; ordinal: number }
export interface BillReviewInput { client_request_id: string; expected_version: number; action: BillReviewAction; note: string }
export interface BillReviewPending { target: BillReviewTarget; input: BillReviewInput }
export interface BillReviewView { case_id: string | null; state: BillReviewState; version: number; created_at: string | null; updated_at: string | null }
export interface BillReviewItem { reconciliation_id: string; bill_date: string; entry: ReconciliationEntry; review: BillReviewView }
export interface BillReviewEvent { version: number; client_request_id: string; action: BillReviewAction; before_state: BillReviewState; after_state: BillReviewState; note: string; actor_subject: string; created_at: string }
export interface BillReviewEventPage { items: BillReviewEvent[]; has_more: boolean; next_cursor: number | null }
export interface BillReviewDetail { item: BillReviewItem; events: BillReviewEvent[]; has_more: boolean; next_cursor: number | null }
export interface BillReviewReceipt { event: BillReviewEvent; current: BillReviewDetail; replayed: boolean }
export interface BillReviewQueue { items: BillReviewItem[]; has_more: boolean; next_cursor: string | null }

const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const obj = (v: unknown, keys: string[]): Record<string, unknown> => {
  if (!v || typeof v !== 'object' || Array.isArray(v) || Object.keys(v).length !== keys.length || keys.some(k => !Object.hasOwn(v, k))) return invalid()
  return v as Record<string, unknown>
}
const integer = (v: unknown, min: number, max: number): number => typeof v === 'number' && Number.isSafeInteger(v) && v >= min && v <= max ? v : invalid()
const bool = (v: unknown): boolean => typeof v === 'boolean' ? v : invalid()
const oneOf = <T extends string>(v: unknown, values: readonly T[]): T => typeof v === 'string' && values.includes(v as T) ? v as T : invalid()
const state = (v: unknown) => oneOf(v, ['unreviewed', 'in_progress', 'recorded'] as const)
const action = (v: unknown) => oneOf(v, ['begin', 'record', 'reopen', 'note'] as const)
const date = (v: unknown): string => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v) && Number.isFinite(Date.parse(v)) && new Date(v).toISOString().slice(0, 10) === v ? v : invalid()
const time = (v: unknown): string => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(v) && Number.isFinite(Date.parse(v)) && date(v.slice(0, 10)) ? v : invalid()
const nextState = (before: BillReviewState, operation: BillReviewAction): BillReviewState => {
  if (before === 'unreviewed' && operation === 'begin' || before === 'recorded' && operation === 'reopen') return 'in_progress'
  if (before === 'in_progress' && operation === 'record') return 'recorded'
  if (before !== 'unreviewed' && operation === 'note') return before
  return invalid()
}
export const billReviewKey = (target: BillReviewTarget) => `${uuid(target.reportId)}:${integer(target.ordinal, 1, 40000)}`
function parseItem(v: unknown): BillReviewItem {
  const p = obj(v, ['reconciliation_id', 'bill_date', 'entry', 'review']), r = obj(p.review, ['case_id', 'state', 'version', 'created_at', 'updated_at'])
  const review: BillReviewView = { case_id: r.case_id === null ? null : uuid(r.case_id), state: state(r.state), version: integer(r.version, 0, 100), created_at: r.created_at === null ? null : time(r.created_at), updated_at: r.updated_at === null ? null : time(r.updated_at) }
  if (review.state === 'unreviewed' ? review.version !== 0 || review.case_id !== null || review.created_at !== null || review.updated_at !== null : review.version === 0 || review.case_id === null || review.created_at === null || review.updated_at === null) return invalid()
  if (review.created_at && review.updated_at && Date.parse(review.updated_at) < Date.parse(review.created_at)) return invalid()
  const entry = parseReconciliationEntry(p.entry)
  if (entry.issue === 'matched' || entry.ordinal > 40000) return invalid()
  return { reconciliation_id: uuid(p.reconciliation_id), bill_date: date(p.bill_date), entry, review }
}
function parseEvent(v: unknown): BillReviewEvent {
  const p = obj(v, ['version', 'client_request_id', 'action', 'before_state', 'after_state', 'note', 'actor_subject', 'created_at'])
  const before_state = state(p.before_state), after_state = state(p.after_state), operation = action(p.action), version = integer(p.version, 1, 100)
  if (nextState(before_state, operation) !== after_state || (version === 1) !== (operation === 'begin')) return invalid()
  if (typeof p.note !== 'string' || normalizeAfterSaleText(p.note) !== p.note || typeof p.actor_subject !== 'string' || !p.actor_subject.trim() || [...p.actor_subject].length > 256 || /\p{C}/u.test(p.actor_subject)) return invalid()
  return { version, client_request_id: uuid(p.client_request_id), action: operation, before_state, after_state, note: p.note, actor_subject: p.actor_subject, created_at: time(p.created_at) }
}
export function parseBillReviewEventPage(v: unknown): BillReviewEventPage {
  const p = obj(v, ['items', 'has_more', 'next_cursor'])
  if (!Array.isArray(p.items) || p.items.length > 20) return invalid()
  const items = p.items.map(parseEvent), has_more = bool(p.has_more), next_cursor = p.next_cursor === null ? null : integer(p.next_cursor, 1, 100)
  if (has_more !== (next_cursor !== null) || has_more && (items.length !== 20 || next_cursor !== items.at(-1)?.version || next_cursor === 1)) return invalid()
  if (!has_more && items.length > 0 && items.at(-1)?.version !== 1) return invalid()
  if (items.some((e, i) => i > 0 && (e.version !== items[i - 1].version - 1 || e.after_state !== items[i - 1].before_state || Date.parse(e.created_at) > Date.parse(items[i - 1].created_at)))) return invalid()
  return { items, has_more, next_cursor }
}
export function parseBillReviewDetail(v: unknown): BillReviewDetail {
  const p = obj(v, ['item', 'events', 'has_more', 'next_cursor']), item = parseItem(p.item)
  const page = parseBillReviewEventPage({ items: p.events, has_more: p.has_more, next_cursor: p.next_cursor })
  if (item.review.version === 0 ? page.items.length !== 0 : page.items[0]?.version !== item.review.version || page.items[0]?.after_state !== item.review.state || page.items[0]?.created_at !== item.review.updated_at) return invalid()
  if (page.items.at(-1)?.version === 1 && page.items.at(-1)?.created_at !== item.review.created_at) return invalid()
  return { item, events: page.items, has_more: page.has_more, next_cursor: page.next_cursor }
}
export function parseBillReviewReceipt(v: unknown): BillReviewReceipt {
  const p = obj(v, ['event', 'current', 'replayed']), event = parseEvent(p.event), current = parseBillReviewDetail(p.current), replayed = bool(p.replayed)
  const historical = current.events.find(e => e.version === event.version)
  if (event.version > current.item.review.version || !replayed && event.version !== current.item.review.version || historical && JSON.stringify(historical) !== JSON.stringify(event)) return invalid()
  return { event, current, replayed }
}
function queueCursor(v: unknown): string {
  if (typeof v !== 'string' || v.length > 43) return invalid()
  const [reportId, ordinal, extra] = v.split(':')
  if (extra !== undefined || reportId !== uuid(reportId).toLowerCase() || !/^[1-9]\d{0,4}$/.test(ordinal)) return invalid()
  return billReviewKey({ reportId, ordinal: Number(ordinal) })
}
export function parseBillReviewQueue(v: unknown): BillReviewQueue {
  const p = obj(v, ['items', 'has_more', 'next_cursor'])
  if (!Array.isArray(p.items) || p.items.length > 20) return invalid()
  const items = p.items.map(parseItem), has_more = bool(p.has_more), next_cursor = p.next_cursor === null ? null : queueCursor(p.next_cursor)
  const keys = items.map(i => billReviewKey({ reportId: i.reconciliation_id, ordinal: i.entry.ordinal }))
  if (new Set(keys).size !== keys.length || has_more !== (next_cursor !== null) || has_more && (items.length !== 20 || keys.at(-1) !== next_cursor)) return invalid()
  return { items, has_more, next_cursor }
}
export function createReconciliationReviewApi(api: Pick<CommerceApi, 'request'>) {
  const base = '/commerce/merchant/reconciliation-reviews'
  const path = (target: BillReviewTarget) => `${base}/${uuid(target.reportId)}/entries/${integer(target.ordinal, 1, 40000)}`
  const sameTarget = (item: BillReviewItem, target: BillReviewTarget) => item.reconciliation_id === target.reportId && item.entry.ordinal === target.ordinal
  const command = (pending: BillReviewPending): BillReviewInput => {
    const p = pending.input, note = normalizeAfterSaleText(p.note)
    if (note === null) return invalid()
    return { client_request_id: uuid(p.client_request_id), expected_version: integer(p.expected_version, 0, 100), action: action(p.action), note }
  }
  const receipt = (v: unknown, pending: BillReviewPending, recovery = false) => {
    const r = parseBillReviewReceipt(v), input = command(pending)
    return sameTarget(r.current.item, pending.target) && r.event.client_request_id === input.client_request_id && r.event.version === input.expected_version + 1 && r.event.action === input.action && r.event.note === input.note && (!recovery || r.replayed) ? r : invalid()
  }
  const request = <T,>(url: string, parse: (v: unknown) => T, signal?: AbortSignal, method = 'GET', body?: unknown) => api.request(url, parse, signal, method, body, undefined, 10000)
  return {
    queue: (filter: BillReviewFilter = 'attention', cursor?: string | null, signal?: AbortSignal) => request(`${base}/queue?state=${oneOf(filter, ['attention', 'recorded', 'all'])}${cursor ? `&cursor=${encodeURIComponent(queueCursor(cursor))}` : ''}`, v => {
      const p = parseBillReviewQueue(v)
      return p.items.every(i => filter === 'all' || (filter === 'recorded' ? i.review.state === 'recorded' : i.review.state !== 'recorded')) ? p : invalid()
    }, signal),
    detail: (target: BillReviewTarget, signal?: AbortSignal) => request(path(target), v => { const d = parseBillReviewDetail(v); return sameTarget(d.item, target) ? d : invalid() }, signal),
    events: (target: BillReviewTarget, cursor: number, signal?: AbortSignal) => request(`${path(target)}/events?cursor=${integer(cursor, 1, 100)}`, v => {
      const p = parseBillReviewEventPage(v)
      return p.items.length === 0 ? cursor === 1 ? p : invalid() : p.items[0].version === cursor - 1 ? p : invalid()
    }, signal),
    submit: (pending: BillReviewPending, signal?: AbortSignal) => request(path(pending.target), v => receipt(v, pending), signal, 'POST', command(pending)),
    recover: (pending: BillReviewPending, signal?: AbortSignal) => request(`${base}/requests/${uuid(pending.input.client_request_id)}`, v => receipt(v, pending, true), signal),
  }
}
export type ReconciliationReviewApi = ReturnType<typeof createReconciliationReviewApi>
