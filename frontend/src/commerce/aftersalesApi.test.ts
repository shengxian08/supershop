import { expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { aftersaleDetail as detail, aftersaleReceipt as receipt, aftersaleSummary } from './aftersalesFixtures'
import { createAftersalesApi, parseAfterSaleDetail, parseAfterSalePage, parseAfterSaleReceipt, normalizeAfterSaleText } from './aftersalesApi'
it('accepts optional server cancellation marker in case summaries and details and rejects nonboolean markers', () => {
  const marked = { ...detail, case: { ...detail.case, cancelled_before_dispatch: true } }
  expect(parseAfterSaleDetail(marked).case.cancelled_before_dispatch).toBe(true)
  expect(parseAfterSalePage({ items: [{ ...aftersaleSummary(), cancelled_before_dispatch: true }], has_more: false, next_cursor: null }).items[0].cancelled_before_dispatch).toBe(true)
  expect(() => parseAfterSaleDetail({ ...marked, case: { ...marked.case, cancelled_before_dispatch: 'yes' } })).toThrow()
})
it('accepts public purchased product previews while preserving legacy summaries and rejecting private list data', () => {
  const line = detail.case.items[0]
  const products = [{ product_id: line.product_id, name: line.name, sku: line.sku, quantity: line.quantity, images: [{ asset_id: receipt.client_request_id, alt: '耳机照片' }] }]
  const page = { items: [{ ...aftersaleSummary(), products }], has_more: false, next_cursor: null }
  expect(parseAfterSalePage(page).items[0]).toMatchObject({ products })
  expect(() => parseAfterSalePage({ ...page, items: [{ ...page.items[0], reason: 'private' }] })).toThrow()
  expect(() => parseAfterSalePage({ ...page, items: [{ ...page.items[0], products: [{ ...products[0], images: [{ asset_id: 'https://external.example/image.jpg', alt: 'x' }] }] }] })).toThrow()
})
it('parses safe summary, private detail and immutable receipt', () => {
  expect(parseAfterSaleDetail(detail)).toEqual(detail)
  expect(parseAfterSalePage({ items: [aftersaleSummary()], has_more: false, next_cursor: null }).items).toHaveLength(1)
  expect(parseAfterSaleReceipt(receipt)).toEqual(receipt)
})
it('accepts current order item image fields in aftersale details and immutable receipts', () => {
  const images = [{ asset_id: detail.case.items[0].product_id, alt: '退款商品照片' }]
  const withImages = { ...detail, case: { ...detail.case, items: detail.case.items.map(item => ({ ...item, images })) } }
  expect(parseAfterSaleDetail(withImages)).toEqual(withImages)
  expect(parseAfterSaleReceipt({ ...receipt, result: withImages }).result).toEqual(withImages)
  expect(parseAfterSaleDetail({ ...withImages, case: { ...withImages.case, items: withImages.case.items.map(item => ({ ...item, images: [] })) } }).case.items[0].images).toEqual([])
  expect(() => parseAfterSaleDetail({ ...withImages, case: { ...withImages.case, items: [{ ...withImages.case.items[0], private_note: 'private' }] } })).toThrow()
  expect(() => parseAfterSaleDetail({ ...withImages, case: { ...withImages.case, items: [{ ...withImages.case.items[0], images: [{ asset_id: 'https://external.test/photo', alt: 'invalid' }] }] } })).toThrow()
})
it.each([{ ...detail.case, private_payload: 'secret' }, { ...detail.case, currency: 'USD' }, { ...detail.case, amount_minor: true }, { ...detail.case, amount_minor: 0 }, { ...detail.case, status: 'succeeded' }, { ...detail.case, updated_at: '2000-01-01T00:00:00Z' }, { ...detail.case, refund_state: 'succeeded' }, { ...detail.case, items: [{ ...detail.case.items[0], line_total_minor: 1 }] }, { ...detail.case, version: 0 }])('rejects malformed case %#', value => expect(() => parseAfterSaleDetail({ ...detail, case: value })).toThrow())
it('rejects private list fields, duplicate events, invalid receipt bindings', () => {
  expect(() => parseAfterSalePage({ items: [detail.case], has_more: false, next_cursor: null })).toThrow()
  expect(() => parseAfterSaleDetail({ ...detail, events: [detail.events[0], detail.events[0]] })).toThrow()
  expect(() => parseAfterSaleReceipt({ ...receipt, case_id: receipt.client_request_id })).toThrow()
  expect(() => parseAfterSaleReceipt({ ...receipt, version: 2 })).toThrow()
})
it('validates actual HTTP microsecond date serialization and case/event chronology at millisecond boundaries', async () => {
  const timestamp = '2026-09-12T00:00:00.123456+00:00', value = { ...detail, case: { ...detail.case, created_at: timestamp, updated_at: timestamp }, events: [{ ...detail.events[0], occurred_at: timestamp }] }
  const fetcher = vi.fn<typeof fetch>(async () => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } }))
  const api = createAftersalesApi(createCommerceApi({ fetcher }))
  expect((await api.detail(detail.case.case_id, false)).events[0].occurred_at).toBe(timestamp)
  expect(() => parseAfterSaleDetail({ ...value, events: [{ ...value.events[0], occurred_at: '2026-09-12T00:00:00.124000+00:00' }] })).toThrow()
})
it('normalizes visible spaces and rejects hidden controls before normalization', () => {
  expect(normalizeAfterSaleText('  合成　 原因  ')).toBe('合成 原因')
  for (const value of [' ', 'a'.repeat(501), 'a\nb', 'a\tb', 'a\u200bb']) expect(normalizeAfterSaleText(value)).toBeNull()
})
it('binds original endpoint, body, request and result using real CSRF HTTP layer', async () => {
  const fetcher = vi.fn<typeof fetch>(async () => new Response(JSON.stringify(receipt), { headers: { 'Content-Type': 'application/json' } }))
  const api = createAftersalesApi(createCommerceApi({ fetcher, csrf: 'c'.repeat(43) }))
  const pending = api.creation(detail.case.order_id, { client_request_id: receipt.client_request_id, reason: detail.case.reason })
  await api.submit(pending)
  expect(fetcher.mock.calls[0][0]).toBe(`/commerce/orders/${detail.case.order_id}/aftersales`)
  const options = fetcher.mock.calls[0][1] as RequestInit
  expect(JSON.parse(options.body as string)).toEqual(pending.body)
  expect(new Headers(options.headers).get('x-csrf-token')).toBe('c'.repeat(43))
  await api.recover(pending)
  expect(fetcher.mock.calls[1][0]).toBe(`/commerce/aftersales/requests/${receipt.client_request_id}`)
  await expect(api.submit({ ...pending, body: { ...pending.body, client_request_id: detail.case.case_id } })).rejects.toThrow()
})
