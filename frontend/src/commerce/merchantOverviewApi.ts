import { CommerceError } from './api'
import type { CommerceApi } from './api'

export const attentionKinds = ['payment_review', 'aftersale_requested', 'return_in_transit', 'refund_review', 'bill_attention'] as const
export type AttentionKind = typeof attentionKinds[number]
export type Overview = { version: 1; snapshot_at: string; buckets: { kind: AttentionKind; count: number; capped: boolean }[] }
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
function object(value: unknown, keys: string[]): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length !== keys.length || keys.some(k => !Object.hasOwn(value, k))) return invalid()
  return value as Record<string, unknown>
}
export function parseMerchantOverview(value: unknown): Overview {
  const p = object(value, ['version', 'snapshot_at', 'buckets'])
  if (p.version !== 1 || typeof p.snapshot_at !== 'string' || p.snapshot_at.length > 40 || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(p.snapshot_at) || !Number.isFinite(Date.parse(p.snapshot_at))) return invalid()
  if (!Array.isArray(p.buckets) || p.buckets.length !== attentionKinds.length) return invalid()
  const buckets = p.buckets.map((value, index) => {
    const b = object(value, ['kind', 'count', 'capped']), kind = attentionKinds[index]
    if (b.kind !== kind || typeof b.count !== 'number' || !Number.isSafeInteger(b.count) || b.count < 0 || b.count > 1000 || typeof b.capped !== 'boolean' || b.capped && b.count !== 1000) return invalid()
    return { kind, count: b.count, capped: b.capped }
  })
  return { version: 1, snapshot_at: p.snapshot_at, buckets }
}
export function createMerchantOverviewApi(api: Pick<CommerceApi, 'request'>) {
  return { read: (signal?: AbortSignal) => api.request('/commerce/merchant/overview', parseMerchantOverview, signal) }
}
export type MerchantOverviewApi = ReturnType<typeof createMerchantOverviewApi>
