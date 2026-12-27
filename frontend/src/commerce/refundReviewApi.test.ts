import { expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { createRefundReviewApi, normalizeRecheckReason, parseManagedRefund, parseRefundRecheck, parseRefundReviewDetail, parseRefundReviewPage, parseRefundNotification } from './refundReviewApi'
import { managedRefundFixture as refund, refundRecheckFixture as operation, resolvedRecheckFixture as resolved, refundNotificationFixture as notification, managedDetailFixture as detail } from './refundReviewFixtures'

it('reads the strict safe refund contract independently of notification hints', () => {
  expect(parseManagedRefund(refund)).toEqual(refund)
  expect(parseRefundRecheck(resolved)).toEqual(resolved)
  expect(parseRefundNotification(notification)).toEqual(notification)
  expect(parseRefundReviewDetail({ ...detail, notifications: [notification] }).refund.state).toBe('review')
})
const refundProduct = { product_id: '71000000-0000-4000-8000-000000000001', sku: 'REFUND-PHOTO-01', name: '退款耳机', quantity: 2, images: [{ asset_id: '72000000-0000-4000-8000-000000000001', alt: '退款耳机主图' }] }
it('reads associated refund products and their image metadata without changing the refund amount', () => {
  const withProducts = { ...refund, products: [refundProduct] }
  expect(parseManagedRefund(withProducts)).toEqual(withProducts)
  expect(parseRefundReviewDetail({ ...detail, refund: withProducts }).refund.products).toEqual([refundProduct])
  expect(parseManagedRefund(withProducts).amount_minor).toBe(refund.amount_minor)
  expect(parseManagedRefund(refund)).toEqual(refund)
})
it.each([
  [refundProduct, refundProduct], Array(51).fill(refundProduct),
  [{ ...refundProduct, quantity: 0 }], [{ ...refundProduct, quantity: 100 }],
  [{ ...refundProduct, private_note: 'private' }],
  [{ ...refundProduct, images: [{ asset_id: refundProduct.images[0].asset_id, alt: '退款耳机', url: 'https://untrusted.test/photo.png' }] }],
])('rejects duplicate, unbounded or unsafe refund product data %#', products => {
  expect(() => parseManagedRefund({ ...refund, products })).toThrow()
})
it.each([
  { ...refund, reason: 'private' }, { ...refund, transaction_id: 'private' }, { ...refund, provider_key: 'private' },
  { ...refund, currency: 'USD' }, { ...refund, amount_minor: 0 }, { ...refund, state: 'refunded' },
  { ...refund, case_status: 'unknown' }, { ...refund, provider_matches: 'yes' }, { ...refund, notification_failed: -1 },
  { ...refund, order_no: 'A\u202eB' }, { ...refund, failure_code: '<private payload>' }, { ...refund, updated_at: '2000-01-01T00:00:00Z' },
])('rejects private, unknown or invalid summaries %#', value => expect(() => parseManagedRefund(value)).toThrow())
it.each([
  { ...operation, status: 'refunded' }, { ...operation, outcome: 'refunded' }, { ...operation, refund_state: 'review' }, { ...operation, finished_at: operation.created_at },
  { ...resolved, finished_at: null }, { ...resolved, outcome: null }, { ...resolved, outcome: 'paid' },
  { ...operation, reason: '\nprivate' }, { ...operation, reason: 'a'.repeat(201) }, { ...operation, raw_payload: {} },
  { ...resolved, status: 'failed', outcome: 'refunded' }, { ...resolved, started_at: '2000-01-01T00:00:00Z' },
])('rejects inconsistent operations %#', value => expect(() => parseRefundRecheck(value)).toThrow())
it.each([
  { ...notification, attempts: 4 }, { ...notification, status: 'done', next_attempt_at: notification.next_attempt_at },
  { ...notification, hint: 'paid' }, { ...notification, digest: 'private' }, { ...notification, event_id: 'private' },
  { ...notification, updated_at: 'bad date' }, { ...notification, next_attempt_at: 'bad date' },
])('rejects unsafe notification rows %#', value => expect(() => parseRefundNotification(value)).toThrow())
it('bounds pages and recent history, checks duplicate identifiers, associations and truncation flags', () => {
  const page = { items: [refund], has_more: false, next_cursor: null }
  expect(parseRefundReviewPage(page).items).toHaveLength(1)
  for (const value of [{ ...page, items: Array(21).fill(refund) }, { ...page, items: [refund, refund] }, { ...page, has_more: true }, { ...page, has_more: true, next_cursor: operation.operation_id }]) expect(() => parseRefundReviewPage(value)).toThrow()
  for (const value of [
    { ...detail, rechecks: [{ ...operation, refund_id: operation.operation_id }] }, { ...detail, rechecks: Array(21).fill(operation) },
    { ...detail, notifications: [notification, notification] }, { ...detail, notifications_has_more: 'yes' }, { ...detail, rechecks_has_more: true },
  ]) expect(() => parseRefundReviewDetail(value)).toThrow()
})
it('rejects control characters before normalizing spacing', () => {
  expect(normalizeRecheckReason('  核实　 退款  结果 ')).toBe('核实 退款 结果')
  for (const reason of [' ', 'a'.repeat(201), 'A\nB', 'A\tB', 'A\u200bB']) expect(normalizeRecheckReason(reason)).toBeNull()
})
it('binds response identifiers and normalized reason; uses CSRF and requests recovery path', async () => {
  const fetcher = vi.fn().mockImplementation(async () => new Response(JSON.stringify(operation), { headers: { 'Content-Type': 'application/json' } }))
  const api = createRefundReviewApi(createCommerceApi({ fetcher, csrf: 'c'.repeat(43) }))
  const body = { client_request_id: operation.client_request_id, reason: operation.reason }
  await api.submit(refund.refund_id, body)
  const options = fetcher.mock.calls[0][1] as RequestInit
  expect(options.body).toBe(JSON.stringify(body)); expect(new Headers(options.headers).get('x-csrf-token')).toBe('c'.repeat(43))
  await api.recheck(refund.refund_id, body.client_request_id)
  expect(fetcher.mock.calls.at(-1)?.[0]).toBe(`/commerce/merchant/refunds/${refund.refund_id}/rechecks/requests/${body.client_request_id}`)
  await expect(api.recheck(refund.refund_id, operation.operation_id)).rejects.toThrow()
  await expect(api.submit(refund.refund_id, { ...body, reason: '另一个原因' })).rejects.toThrow()
  fetcher.mockImplementation(async () => new Response(JSON.stringify({ items: [refund], has_more: false, next_cursor: null }), { headers: { 'Content-Type': 'application/json' } }))
  await api.list()
  expect(fetcher.mock.calls.at(-1)?.[0]).toBe('/commerce/merchant/refunds?state=attention')
  await expect(api.list('succeeded')).rejects.toThrow()
})
