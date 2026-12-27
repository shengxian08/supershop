import { uuid } from '../api/contracts'
import { CommerceError } from './api'
import type { CommerceApi, Page } from './api'
import { parseMerchantSummary } from './fulfillmentApi'
import type { MerchantOrderSummary } from './fulfillmentApi'

export interface MerchantNotification { notification_id: string; kind: 'order_paid'; occurred_at: string; read_at: string | null; order: MerchantOrderSummary }
export interface MerchantNotificationPage extends Page<MerchantNotification> { unread_count: number; pending_dispatch_count: number }
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const object = (v: unknown, keys: string[]): Record<string, unknown> => {
  if (!v || typeof v !== 'object' || Array.isArray(v) || Object.keys(v).length !== keys.length || keys.some(key => !Object.hasOwn(v, key))) return invalid()
  return v as Record<string, unknown>
}
const date = (v: unknown): string => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T/.test(v) && Number.isFinite(Date.parse(v)) ? v : invalid()
const cursor = (v: unknown): string => typeof v === 'string' && /^[01]:/.test(v) && v.length === 38 ? `${v[0]}:${uuid(v.slice(2))}` : invalid()
export function parseMerchantNotification(v: unknown): MerchantNotification {
  const raw = object(v, ['notification_id', 'kind', 'occurred_at', 'read_at', 'order'])
  const notification_id = uuid(raw.notification_id), order = parseMerchantSummary(raw.order)
  if (raw.kind !== 'order_paid' || notification_id !== order.order_id || !order.items?.length) return invalid()
  return { notification_id, kind: 'order_paid', occurred_at: date(raw.occurred_at), read_at: raw.read_at === null ? null : date(raw.read_at), order }
}
export function parseMerchantNotificationPage(v: unknown): MerchantNotificationPage {
  const raw = object(v, ['items', 'unread_count', 'pending_dispatch_count', 'has_more', 'next_cursor'])
  if (!Array.isArray(raw.items) || raw.items.length > 20 || typeof raw.unread_count !== 'number' || !Number.isSafeInteger(raw.unread_count) || raw.unread_count < 0 || typeof raw.has_more !== 'boolean') return invalid()
  if (typeof raw.pending_dispatch_count !== 'number' || !Number.isSafeInteger(raw.pending_dispatch_count) || raw.pending_dispatch_count < 0) return invalid()
  const items = raw.items.map(parseMerchantNotification), next_cursor = raw.next_cursor === null ? null : cursor(raw.next_cursor), last = items.at(-1)
  const lastPhase = last && ['paid','processing'].includes(last.order.status) ? '0' : '1'
  if (new Set(items.map(item => item.notification_id)).size !== items.length || raw.has_more !== (next_cursor !== null) || (raw.has_more && (items.length !== 20 || next_cursor !== `${lastPhase}:${last?.notification_id}`))) return invalid()
  return { items, unread_count: raw.unread_count, pending_dispatch_count:raw.pending_dispatch_count, has_more: raw.has_more, next_cursor }
}
export function createMerchantNotificationApi(api: Pick<CommerceApi, 'request'>) {
  return {
    list: (after?: string | null, signal?: AbortSignal) => api.request(`/commerce/merchant/notifications${after ? `?cursor=${encodeURIComponent(cursor(after))}` : ''}`, parseMerchantNotificationPage, signal, 'GET', undefined, undefined, 10000),
    read: (id: string, signal?: AbortSignal) => api.request(`/commerce/merchant/notifications/${uuid(id)}/read`, value => {
      const parsed = parseMerchantNotification(value)
      return parsed.notification_id === id && parsed.read_at !== null ? parsed : invalid()
    }, signal, 'POST', undefined, undefined, 10000),
  }
}
export type MerchantNotificationApi = ReturnType<typeof createMerchantNotificationApi>
