import { expect, it, vi } from 'vitest'
import { createFulfillmentApi, parseFulfillment, parseMerchantDetail, parseMerchantPage, validDispatch } from './fulfillmentApi'
import { detailFixture, fulfillmentFixture, merchantSummary, receivedFixture } from './fulfillmentFixtures'
import { createCommerceApi } from './api'

it('parses only coherent merchant and customer records without inventing carrier states', () => {
  expect(parseFulfillment(fulfillmentFixture)).toEqual(fulfillmentFixture)
  expect(parseFulfillment(receivedFixture)).toEqual(receivedFixture)
  expect(parseMerchantDetail(detailFixture).order.status).toBe('paid')
  expect(parseMerchantPage({ items: [merchantSummary], has_more: true, next_cursor: `0:${merchantSummary.order_id}` }).items).toHaveLength(1)
})
it('binds the queue bucket in order cursors and encodes subsequent requests',async()=>{
  const cursor=`0:${merchantSummary.order_id}`
  const request=vi.fn(async(_path,parse)=>parse({items:[merchantSummary],has_more:false,next_cursor:null}))
  await createFulfillmentApi({request}).orders(cursor)
  expect(request.mock.calls[0][0]).toBe(`/commerce/merchant/orders?cursor=${encodeURIComponent(cursor)}`)
  expect(()=>parseMerchantPage({items:[merchantSummary],has_more:true,next_cursor:`1:${merchantSummary.order_id}`})).toThrow()
})
it.each([
  { ...fulfillmentFixture, shipment: null },
  { ...fulfillmentFixture, events: [] },
  { ...fulfillmentFixture, shipment: { ...fulfillmentFixture.shipment, source: 'customer_confirmed' } },
  { ...fulfillmentFixture, shipment: { ...fulfillmentFixture.shipment, status: 'in_transit' } },
  { ...fulfillmentFixture, shipment: { ...fulfillmentFixture.shipment, tracking_number: 'https://evil.example' } },
  { ...fulfillmentFixture, shipment: { ...fulfillmentFixture.shipment, carrier: 'A\u202eB' } },
  { ...fulfillmentFixture, shipment: { ...fulfillmentFixture.shipment, updated_at: '2000-01-01T00:00:00Z' } },
  { ...receivedFixture, events: [...receivedFixture.events].reverse() },
  { ...fulfillmentFixture, address: 'private' },
])('rejects inconsistent or untrusted fulfillment responses %#', value => expect(() => parseFulfillment(value)).toThrow())
it('rejects addresses in merchant summaries, mismatched details and inconsistent pagination', () => {
  for (const page of [
    { items: [{ ...merchantSummary, shipping: detailFixture.order.shipping }], has_more: false, next_cursor: null },
    { items: [merchantSummary, merchantSummary], has_more: false, next_cursor: null },
    { items: [merchantSummary], has_more: true, next_cursor: fulfillmentFixture.shipment!.shipment_id },
    { items: [], has_more: true, next_cursor: merchantSummary.order_id },
  ]) expect(() => parseMerchantPage(page)).toThrow()
  expect(() => parseMerchantDetail({ ...detailFixture, fulfillment: fulfillmentFixture })).toThrow()
  expect(() => parseMerchantDetail({ ...detailFixture, fulfillment: { ...detailFixture.fulfillment, order_id: fulfillmentFixture.shipment!.shipment_id } })).toThrow()
})
it.each([[' ', 'ABC'], ['A'.repeat(101), 'ABC'], ['A\n', 'ABC'], ['A\u200b', 'ABC'], ['快递', '中123'], ['快递', 'A_B'], ['快递', 'A'.repeat(101)], ['快递', ' A'], ['快递', 'A\n']])('rejects invalid dispatch input %j %j', (carrier, tracking) => expect(validDispatch(carrier, tracking)).toBe(false))
it('accepts Unicode carrier names and boundary length ASCII waybills', () => { expect(validDispatch('测试快递', 'A-1')).toBe(true); expect(validDispatch('商'.repeat(100), 'a'.repeat(100))).toBe(true) })
it('uses CommerceApi CSRF and rejects a mismatched order in a successful write response', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(fulfillmentFixture), { status: 200, headers: { 'Content-Type': 'application/json' } }))
  const api = createFulfillmentApi(createCommerceApi({ fetcher, csrf: 'c'.repeat(43) }))
  const body = { client_request_id: crypto.randomUUID(), carrier: '测试快递', tracking_number: 'TEST-001' }
  await api.dispatch(fulfillmentFixture.order_id, body)
  expect(fetcher.mock.calls[0][0]).toBe(`/commerce/merchant/orders/${fulfillmentFixture.order_id}/dispatch`)
  const options = fetcher.mock.calls[0][1] as RequestInit
  expect(new Headers(options.headers).get('X-CSRF-Token')).toBe('c'.repeat(43)); expect(options.body).toBe(JSON.stringify(body))
  fetcher.mockResolvedValue(new Response(JSON.stringify(fulfillmentFixture), { status: 200 }))
  await expect(api.receive(fulfillmentFixture.shipment!.shipment_id, { client_request_id: crypto.randomUUID(), shipment_id: fulfillmentFixture.shipment!.shipment_id })).rejects.toThrow()
})
it('treats success replies without the requested shipment or dispatch contents as unknown', async () => {
  const request = vi.fn(async (_path, parse) => parse(receivedFixture))
  const api = createFulfillmentApi({ request })
  await expect(api.dispatch(fulfillmentFixture.order_id, { client_request_id: crypto.randomUUID(), carrier: '其他承运商', tracking_number: 'TEST-001' })).rejects.toThrow()
  await expect(api.receive(fulfillmentFixture.order_id, { client_request_id: crypto.randomUUID(), shipment_id: crypto.randomUUID() })).rejects.toThrow()
})
