import { uuid } from '../api/contracts'
import { CommerceError, parseImages } from './api'
import type { CommerceApi } from './api'
import { parseFulfillment, validDispatch } from './fulfillmentApi'
import type { FulfillmentView } from './fulfillmentApi'
import type { PurchaseLine } from './purchasingApi'

export interface DispatchProposal {
  proposal_id: string; client_request_id: string; digest: string
  input: { order_id: string; carrier: string; tracking_number: string }
  order: { order_id: string; order_no: string; status: 'paid'; currency: string; total_amount_minor: number; items: PurchaseLine[]; created_at: string }
  status: 'pending' | 'applied' | 'rejected' | 'expired' | 'stale'
  created_at: string; expires_at: string; finished_at: string | null; result: FulfillmentView | null
}
export interface DispatchRecovery { id: string; digest: string; action: 'confirm' | 'reject'; expected?: { order_id: string; order_no: string; carrier: string; tracking_number: string; client_request_id: string }; batch?: boolean; batchSource?: { proposalIds: string[]; sessionId: string; runId: string } }
export interface DispatchBatchRequest { proposal_id: string; digest: string }
export interface DispatchBatchResult {
  items: { proposal_id: string; status: 'applied' | 'failed' | 'unknown'; proposal: DispatchProposal | null; error_code: string | null }[]
  applied_count: number; failed_count: number; unknown_count: number
}
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const obj = (v: unknown, keys: string[]): Record<string, unknown> => {
  if (!v || typeof v !== 'object' || Array.isArray(v) || Object.keys(v).length !== keys.length || keys.some(key => !Object.hasOwn(v, key))) return invalid()
  return v as Record<string, unknown>
}
const str = (v: unknown, max: number): string => typeof v === 'string' && !!v.trim() && [...v].length <= max && !/\p{C}/u.test(v) ? v : invalid()
const int = (v: unknown, min = 0, max = 9e12): number => typeof v === 'number' && Number.isSafeInteger(v) && v >= min && v <= max ? v : invalid()
const currency = (v: unknown): string => typeof v === 'string' && /^[A-Z]{3}$/.test(v) ? v : invalid()
const date = (v: unknown): string => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T/.test(v) && Number.isFinite(Date.parse(v)) ? v : invalid()
export function parseDispatchProposal(value: unknown): DispatchProposal {
  if (new TextEncoder().encode(JSON.stringify(value)).length > 65536) return invalid()
  const p = obj(value, ['proposal_id', 'client_request_id', 'digest', 'input', 'order', 'status', 'created_at', 'expires_at', 'finished_at', 'result'])
  const i = obj(p.input, ['order_id', 'carrier', 'tracking_number']), o = obj(p.order, ['order_id', 'order_no', 'status', 'currency', 'total_amount_minor', 'items', 'created_at'])
  const input = { order_id: uuid(i.order_id), carrier: str(i.carrier, 100), tracking_number: str(i.tracking_number, 100) }
  if (!validDispatch(input.carrier, input.tracking_number) || o.status !== 'paid' || !Array.isArray(o.items) || !o.items.length || o.items.length > 50) return invalid()
  const items = o.items.map(value => {
    const hasImages = !!value && typeof value === 'object' && Object.hasOwn(value, 'images')
    const l = obj(value, ['product_id', 'sku', 'name', 'quantity', 'unit_price_minor', 'line_total_minor', 'currency', ...(hasImages ? ['images'] : [])])
    let images: PurchaseLine['images']
    if (hasImages) {
      if (!Array.isArray(l.images) || l.images.length > 8) return invalid()
      for (const image of l.images) obj(image, ['asset_id', 'alt'])
      images = parseImages(l.images)
    }
    const quantity = int(l.quantity, 1, 99), unit_price_minor = int(l.unit_price_minor), line_total_minor = int(l.line_total_minor, 0, 9e12 * 99)
    if (quantity * unit_price_minor !== line_total_minor) return invalid()
    return { product_id: uuid(l.product_id), sku: str(l.sku, 64), name: str(l.name, 200), quantity, unit_price_minor, line_total_minor, currency: currency(l.currency), ...(hasImages ? { images } : {}) }
  })
  const order = { order_id: uuid(o.order_id), order_no: str(o.order_no, 80), status: 'paid' as const, currency: currency(o.currency), total_amount_minor: int(o.total_amount_minor), items, created_at: date(o.created_at) }
  if (order.order_id !== input.order_id || new Set(items.map(l => l.product_id)).size !== items.length || items.some(l => l.currency !== order.currency) || items.reduce((sum, l) => sum + l.line_total_minor, 0) !== order.total_amount_minor) return invalid()
  const digest = str(p.digest, 64), created_at = date(p.created_at), expires_at = date(p.expires_at), finished_at = p.finished_at === null ? null : date(p.finished_at)
  if (!/^[a-f0-9]{64}$/.test(digest) || !['pending', 'applied', 'rejected', 'expired', 'stale'].includes(p.status as string) || Date.parse(expires_at) - Date.parse(created_at) !== 900000 || Date.parse(order.created_at) > Date.parse(created_at)) return invalid()
  if ((p.status === 'pending') !== (finished_at === null) || (finished_at && Date.parse(finished_at) < Date.parse(created_at))) return invalid()
  const result = p.result === null ? null : parseFulfillment(p.result)
  if ((p.status === 'applied') !== (result !== null)) return invalid()
  if (result && (result.order_id !== order.order_id || result.shipment?.status !== 'label_created' || result.shipment.carrier !== input.carrier || result.shipment.tracking_number !== input.tracking_number)) return invalid()
  return { proposal_id: uuid(p.proposal_id), client_request_id: uuid(p.client_request_id), digest, input, order, status: p.status as DispatchProposal['status'], created_at, expires_at, finished_at, result }
}
export function parseDispatchProposalList(value: unknown): DispatchProposal[] {
  const raw = obj(value, ['items'])
  if (!Array.isArray(raw.items) || raw.items.length > 20) return invalid()
  const items = raw.items.map(parseDispatchProposal)
  return new Set(items.map(p => p.proposal_id)).size === items.length ? items : invalid()
}
export function parseDispatchBatch(value: unknown, requested: DispatchBatchRequest[]): DispatchBatchResult {
  const raw = obj(value, ['items', 'applied_count', 'failed_count', 'unknown_count'])
  if (!Array.isArray(raw.items) || raw.items.length !== requested.length || !requested.length || requested.length > 8 || new Set(requested.map(item => item.proposal_id)).size !== requested.length) return invalid()
  const items = raw.items.map((value, index) => {
    const item = obj(value, ['proposal_id', 'status', 'proposal', 'error_code']), proposal_id = uuid(item.proposal_id)
    if (proposal_id !== requested[index].proposal_id || !['applied', 'failed', 'unknown'].includes(item.status as string)) return invalid()
    const proposal = item.proposal === null ? null : parseDispatchProposal(item.proposal)
    const error_code = item.error_code === null ? null : str(item.error_code, 100)
    if (proposal && (proposal.proposal_id !== proposal_id || proposal.digest !== requested[index].digest)) return invalid()
    if (item.status === 'applied' && (!proposal || proposal.status !== 'applied' || error_code !== null) || item.status !== 'applied' && proposal?.status === 'applied') return invalid()
    return { proposal_id, status: item.status as 'applied' | 'failed' | 'unknown', proposal, error_code }
  })
  const applied_count = int(raw.applied_count, 0, 8), failed_count = int(raw.failed_count, 0, 8), unknown_count = int(raw.unknown_count, 0, 8)
  if (applied_count !== items.filter(item => item.status === 'applied').length || failed_count !== items.filter(item => item.status === 'failed').length || unknown_count !== items.filter(item => item.status === 'unknown').length) return invalid()
  return { items, applied_count, failed_count, unknown_count }
}
export function createDispatchProposalApi(api: Pick<CommerceApi, 'request'>) {
  const request = <T,>(path: string, parse: (v: unknown) => T, signal?: AbortSignal, method = 'GET', body?: unknown) => api.request(path, parse, signal, method, body, undefined, 10000)
  const result = (id: string, digest?: string) => (v: unknown) => {
    const parsed = parseDispatchProposal(v)
    return parsed.proposal_id === id && (!digest || parsed.digest === digest) ? parsed : invalid()
  }
  return {
    list: (signal?: AbortSignal) => request('/commerce/dispatch-proposals', parseDispatchProposalList, signal),
    get: (id: string, signal?: AbortSignal) => request(`/commerce/dispatch-proposals/${uuid(id)}`, result(id), signal),
    confirm: (id: string, digest: string, signal?: AbortSignal) => request(`/commerce/dispatch-proposals/${uuid(id)}/confirm`, v => { const p = result(id, digest)(v); return p.status !== 'pending' ? p : invalid() }, signal, 'POST', { digest }),
    reject: (id: string, signal?: AbortSignal) => request(`/commerce/dispatch-proposals/${uuid(id)}/reject`, v => { const p = result(id)(v); return p.status !== 'pending' ? p : invalid() }, signal, 'POST', {}),
    confirmBatch: (items: DispatchBatchRequest[], signal?: AbortSignal) => {
      if (!items.length || items.length > 8 || new Set(items.map(item => item.proposal_id)).size !== items.length || items.some(item => !/^[a-f0-9]{64}$/.test(item.digest))) return Promise.reject(new CommerceError(0, 'invalid'))
      const body = { items: items.map(item => ({ proposal_id: uuid(item.proposal_id), digest: item.digest })) }
      return api.request('/commerce/dispatch-proposals/confirm-batch', value => parseDispatchBatch(value, body.items), signal, 'POST', body, undefined, 30000)
    },
  }
}
type DispatchApi = ReturnType<typeof createDispatchProposalApi>
export type DispatchProposalApi = Omit<DispatchApi, 'confirmBatch'> & Partial<Pick<DispatchApi, 'confirmBatch'>>
