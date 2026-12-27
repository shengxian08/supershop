import { expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { createPaymentReviewApi, normalizeRecheckReason, parseManagedPayment, parsePaymentRecheck, parsePaymentReviewDetail, parsePaymentReviewPage } from './paymentReviewApi'
import { managedPaymentFixture as payment, paymentRecheckFixture as operation, resolvedRecheckFixture as resolved } from './paymentReviewFixtures'

it('accepts optional payment products, validates image associations and retains legacy responses', () => {
  const product = { product_id: payment.order_id, sku: 'CUP', name: '保温杯', quantity: 2, images: [{ asset_id: operation.operation_id, alt: '商品图片' }] }
  expect(parseManagedPayment({ ...payment, products: [product] }).products).toEqual([product])
  expect(parseManagedPayment(payment)).toEqual(payment)
  for (const products of [[{ ...product, quantity: 0 }], [product, product], [{ ...product, images: [{ url: 'https://invalid.example' }] }]]) expect(() => parseManagedPayment({ ...payment, products })).toThrow()
})

it('reads safe payment summaries even with disabled or mismatched provider and inconsistent order awaiting investigation', () => {
  expect(parseManagedPayment(payment)).toEqual(payment)
  expect(parseManagedPayment({ ...payment, provider_matches: false, reservation_status: 'released' }).provider_matches).toBe(false)
  expect(parsePaymentRecheck(resolved)).toEqual(resolved)
})
it.each([
  { ...payment, shipping: {} }, { ...payment, code_url: 'weixin://private' }, { ...payment, payer: 'private' },
  { ...payment, currency: 'USD' }, { ...payment, amount_minor: 0 }, { ...payment, state: 'refunded' },
  { ...payment, order_status: 'a'.repeat(81) }, { ...payment, provider_matches: 'yes' }, { ...payment, reservation_status: 'unlocked' },
  { ...payment, transaction_id: 'A\u202eB' }, { ...payment, failure_code: '<private payload>' }, { ...payment, updated_at: '2000-01-01T00:00:00Z' },
])('rejects untrusted/private managed payment fields %#', value => expect(() => parseManagedPayment(value)).toThrow())
it.each([
  { ...operation, status: 'paid' }, { ...operation, outcome: 'paid' }, { ...operation, finished_at: operation.created_at },
  { ...resolved, finished_at: null }, { ...resolved, outcome: null }, { ...resolved, outcome: 'refunded' },
  { ...operation, reason: '\nprivate' }, { ...operation, reason: 'a'.repeat(201) }, { ...operation, raw_payload: {} },
  { ...resolved, status: 'failed', outcome: 'paid' }, { ...resolved, started_at: '2000-01-01T00:00:00Z' },
])('rejects inconsistent operations %#', value => expect(() => parsePaymentRecheck(value)).toThrow())
it('bounds pages and details, verifies associations and cursor consistency', () => {
  const page = { items: [payment], has_more: false, next_cursor: null }
  expect(parsePaymentReviewPage(page).items).toHaveLength(1)
  for (const value of [{ ...page, items: Array(21).fill(payment) }, { ...page, items: [payment, payment] }, { ...page, has_more: true }, { ...page, has_more: true, next_cursor: operation.operation_id }]) expect(() => parsePaymentReviewPage(value)).toThrow()
  expect(() => parsePaymentReviewDetail({ payment, rechecks: [{ ...operation, payment_id: operation.operation_id }] })).toThrow()
  expect(() => parsePaymentReviewDetail({ payment, rechecks: Array(21).fill(operation) })).toThrow()
})
it('normalizes visible spacing while rejecting blank, excessive and hidden-control reasons', () => {
  expect(normalizeRecheckReason('  核实　 支付  结果 ')).toBe('核实 支付 结果')
  for (const reason of [' ', 'a'.repeat(201), 'A\nB', 'A\tB', 'A\u200bB']) expect(normalizeRecheckReason(reason)).toBeNull()
})
it('uses real CSRF and immutable recovery identity, binds results and sends all-state/cursor filters', async () => {
  const fetcher = vi.fn().mockImplementation(async () => new Response(JSON.stringify(operation), { headers: { 'Content-Type': 'application/json' } }))
  const api = createPaymentReviewApi(createCommerceApi({ fetcher, csrf: 'c'.repeat(43) }))
  const body = { client_request_id: operation.client_request_id, reason: operation.reason }
  await api.submit(payment.payment_id, body)
  const options = fetcher.mock.calls[0][1] as RequestInit
  expect(options.body).toBe(JSON.stringify(body)); expect(new Headers(options.headers).get('x-csrf-token')).toBe('c'.repeat(43))
  await expect(api.recheck(payment.payment_id, operation.operation_id)).rejects.toThrow()
  await expect(api.submit(payment.payment_id, { ...body, reason: '另一个原因' })).rejects.toThrow()
  fetcher.mockImplementation(async () => new Response(JSON.stringify({ items: [], has_more: false, next_cursor: null }), { headers: { 'Content-Type': 'application/json' } }))
  await api.list('all', payment.payment_id)
  expect(fetcher.mock.calls.at(-1)?.[0]).toBe(`/commerce/merchant/payments?state=all&cursor=${payment.payment_id}`)
})
