import { uuid } from '../api/contracts'
import { CommerceError } from './api'
import type { CommerceApi } from './api'

const failures = ['PAYMENT_UNAVAILABLE', 'PAYMENT_NOT_FOUND', 'PAYMENT_CONFLICT', 'PAYMENT_INVALID', 'PAYMENT_AMOUNT_UNSUPPORTED', 'PAYMENT_VERIFICATION_FAILED', 'PAYMENT_REVIEW_REQUIRED', 'PAYMENT_STORAGE_UNAVAILABLE'] as const
export interface PaymentView {
  payment_id: string; order_id: string; provider: 'wechatpay'; state: 'creating' | 'open' | 'processing' | 'paid' | 'expired' | 'review'
  amount_minor: number; currency: 'CNY'; code_url: string | null; cancel_requested: boolean; expires_at: string; updated_at: string; failure_code: typeof failures[number] | null
}
export interface PaymentConfig { enabled: boolean; provider: 'wechatpay'; mode: 'native' }
const invalid = (): never => { throw new CommerceError(0, 'invalid') }
const obj = (v: unknown): Record<string, unknown> => v !== null && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : invalid()
const date = (v: unknown): string => typeof v === 'string' && v.length <= 40 && /^\d{4}-\d{2}-\d{2}T/.test(v) && Number.isFinite(Date.parse(v)) ? v : invalid()
const oneOf = <T extends string>(v: unknown, values: readonly T[]): T => typeof v === 'string' && values.includes(v as T) ? v as T : invalid()
// Native payment codes are data for a local QR renderer, never navigation URLs.
export const isWechatCode = (v: unknown): v is string => typeof v === 'string' && v.length <= 2048 && /^weixin:\/\/wxpay\/bizpayurl(?:\/up)?\?[A-Za-z0-9_~.!$&'()*+,;=:@%/?-]+$/.test(v) && !/[\r\n]/.test(v)
export function parsePayment(value: unknown): PaymentView {
  const v = obj(value)
  if (v.provider !== 'wechatpay' || v.currency !== 'CNY' || typeof v.cancel_requested !== 'boolean'
    || typeof v.amount_minor !== 'number' || !Number.isSafeInteger(v.amount_minor) || v.amount_minor <= 0 || v.amount_minor > 9e12
    || (v.code_url !== null && !isWechatCode(v.code_url))) return invalid()
  return { payment_id: uuid(v.payment_id), order_id: uuid(v.order_id), provider: 'wechatpay', currency: 'CNY', amount_minor: v.amount_minor,
    state: oneOf(v.state, ['creating', 'open', 'processing', 'paid', 'expired', 'review'] as const), code_url: v.code_url as string | null,
    cancel_requested: v.cancel_requested, expires_at: date(v.expires_at), updated_at: date(v.updated_at), failure_code: v.failure_code === null ? null : oneOf(v.failure_code, failures) }
}
export function createPaymentApi(api: Pick<CommerceApi, 'request'>) {
  const result = (id: string) => (v: unknown) => { const payment = parsePayment(v); return payment.order_id === id ? payment : invalid() }
  const path = (id: string) => `/commerce/orders/${uuid(id)}/payment`
  return {
    config: (signal?: AbortSignal) => api.request('/commerce/payments/config', (v): PaymentConfig => {
      const c = obj(v); if (typeof c.enabled !== 'boolean' || c.provider !== 'wechatpay' || c.mode !== 'native') return invalid()
      return { enabled: c.enabled, provider: 'wechatpay', mode: 'native' }
    }, signal),
    get: (id: string, signal?: AbortSignal) => api.request(path(id), result(id), signal),
    start: (id: string, requestId: string, signal?: AbortSignal) => api.request(path(id), result(id), signal, 'POST', { client_request_id: uuid(requestId) }),
    cancel: (id: string, signal?: AbortSignal) => api.request(`${path(id)}/cancel`, result(id), signal, 'POST', {}),
  }
}
export type PaymentApi = ReturnType<typeof createPaymentApi>
