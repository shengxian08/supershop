import { uuid } from '../api/contracts'
import { CommerceError, type CommerceApi } from './api'

export interface CartProposal {
  proposal_id: string; client_request_id: string; digest: string
  input: { product_id: string; quantity: number }
  snapshot: { product: { product_id: string; sku: string; name: string; unit_price_minor: number; currency: string; purchasable: boolean }; cart_version: number; before_quantity: number; available_quantity: number }
  status: 'pending' | 'applied' | 'rejected' | 'expired' | 'stale'
  created_at: string; expires_at: string; finished_at: string | null
  result: { product_id: string; quantity: number; cart_version: number } | null
}
export interface CartRecovery { id: string; digest: string; action: 'confirm' | 'reject' }
export interface ExpiredProposalSummary { expired_count: number; cutoff: string }
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const obj = (v: unknown, keys: string[]): Record<string, unknown> => {
  if (!v || typeof v !== 'object' || Array.isArray(v) || Object.keys(v).length !== keys.length || keys.some(key => !Object.hasOwn(v, key))) return invalid()
  return v as Record<string, unknown>
}
const str = (v: unknown, max: number): string => typeof v === 'string' && !!v.trim() && [...v].length <= max && !/\p{C}/u.test(v) ? v : invalid()
const int = (v: unknown, max = 9e12): number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0 && v <= max ? v : invalid()
const date = (v: unknown): string => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T/.test(v) && Number.isFinite(Date.parse(v)) ? v : invalid()
export function parseCartProposal(value: unknown): CartProposal {
  if (new TextEncoder().encode(JSON.stringify(value)).length > 16384) return invalid()
  const p = obj(value, ['proposal_id', 'client_request_id', 'digest', 'input', 'snapshot', 'status', 'created_at', 'expires_at', 'finished_at', 'result'])
  const i = obj(p.input, ['product_id', 'quantity']), s = obj(p.snapshot, ['product', 'cart_version', 'before_quantity', 'available_quantity'])
  const product = obj(s.product, ['product_id', 'sku', 'name', 'unit_price_minor', 'currency', 'purchasable'])
  const input = { product_id: uuid(i.product_id), quantity: int(i.quantity, 99) }
  const currency = str(product.currency, 3)
  if (!/^[A-Z]{3}$/.test(currency) || typeof product.purchasable !== 'boolean') return invalid()
  const snapshot = { product: { product_id: uuid(product.product_id), sku: str(product.sku, 64), name: str(product.name, 200), unit_price_minor: int(product.unit_price_minor), currency, purchasable: product.purchasable }, cart_version: int(s.cart_version), before_quantity: int(s.before_quantity, 99), available_quantity: int(s.available_quantity, 1e9) }
  if (snapshot.product.product_id !== input.product_id || snapshot.before_quantity === input.quantity || input.quantity > 0 && !snapshot.product.purchasable) return invalid()
  const digest = str(p.digest, 64), created_at = date(p.created_at), expires_at = date(p.expires_at), finished_at = p.finished_at === null ? null : date(p.finished_at)
  if (!/^[a-f0-9]{64}$/.test(digest) || !['pending', 'applied', 'rejected', 'expired', 'stale'].includes(p.status as string) || Date.parse(expires_at) - Date.parse(created_at) !== 900000) return invalid()
  if ((p.status === 'pending') !== (finished_at === null) || finished_at && Date.parse(finished_at) < Date.parse(created_at)) return invalid()
  let result: CartProposal['result'] = null
  if (p.result !== null) {
    const r = obj(p.result, ['product_id', 'quantity', 'cart_version'])
    result = { product_id: uuid(r.product_id), quantity: int(r.quantity, 99), cart_version: int(r.cart_version) }
    if (result.product_id !== input.product_id || result.quantity !== input.quantity || result.cart_version !== snapshot.cart_version + 1) return invalid()
  }
  if ((p.status === 'applied') !== (result !== null)) return invalid()
  return { proposal_id: uuid(p.proposal_id), client_request_id: uuid(p.client_request_id), digest, input, snapshot, status: p.status as CartProposal['status'], created_at, expires_at, finished_at, result }
}
export function createCartProposalApi(api: Pick<CommerceApi, 'request'>) {
  const request = <T,>(path: string, parse: (v: unknown) => T, signal?: AbortSignal, method = 'GET', body?: unknown) => api.request(path, parse, signal, method, body, undefined, 10000)
  const result = (id: string, digest?: string) => (v: unknown) => {
    const parsed = parseCartProposal(v)
    return parsed.proposal_id === id && (!digest || parsed.digest === digest) ? parsed : invalid()
  }
  return {
    list: (signal?: AbortSignal) => request('/commerce/cart-proposals', v => {
      const raw = obj(v, ['items'])
      if (!Array.isArray(raw.items) || raw.items.length > 20) return invalid()
      const items = raw.items.map(parseCartProposal)
      return new Set(items.map(p => p.proposal_id)).size === items.length ? items : invalid()
    }, signal),
    get: (id: string, signal?: AbortSignal) => request(`/commerce/cart-proposals/${uuid(id)}`, result(id), signal),
    confirm: (id: string, digest: string, signal?: AbortSignal) => request(`/commerce/cart-proposals/${uuid(id)}/confirm`, v => { const p = result(id, digest)(v); return p.status !== 'pending' ? p : invalid() }, signal, 'POST', { digest }),
    reject: (id: string, signal?: AbortSignal) => request(`/commerce/cart-proposals/${uuid(id)}/reject`, v => { const p = result(id)(v); return p.status !== 'pending' ? p : invalid() }, signal, 'POST', {}),
    expiredSummary: (signal?: AbortSignal) => request('/commerce/cart-proposals/expired-summary', v => {
      const raw = obj(v, ['expired_count', 'cutoff'])
      return { expired_count: int(raw.expired_count, 10000), cutoff: date(raw.cutoff) }
    }, signal),
    clearExpired: (signal?: AbortSignal, expiredBefore?: string) => request('/commerce/cart-proposals/clear-expired', v => {
      const raw = obj(v, ['cleared_count'])
      return { cleared_count: int(raw.cleared_count, 10000) }
    }, signal, 'POST', expiredBefore ? { expired_before: date(expiredBefore) } : {}),
  }
}
export type CartProposalApi = ReturnType<typeof createCartProposalApi>
