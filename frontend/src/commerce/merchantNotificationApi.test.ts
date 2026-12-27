import { expect, it, vi } from 'vitest'
import { createMerchantNotificationApi, parseMerchantNotification, parseMerchantNotificationPage } from './merchantNotificationApi'
import { merchantSummary } from './fulfillmentFixtures'
import { orderFixture } from './purchasingFixtures'

const notice = { notification_id: merchantSummary.order_id, kind: 'order_paid', occurred_at: merchantSummary.created_at, read_at: null,
  order: { ...merchantSummary, items: orderFixture.items.map(line => ({ ...line, images: [{ asset_id: '70000000-0000-4000-8000-000000000001', alt: '实拍' }] })) } }
const page = { items: [notice], unread_count: 1, pending_dispatch_count:1, has_more: false, next_cursor: null }
it('reads bounded messages with current photos and immutable order amounts', () => {
  expect(parseMerchantNotificationPage(page).items[0].order.items?.[0].images?.[0].alt).toBe('实拍')
  expect(parseMerchantNotification(notice).read_at).toBeNull()
  expect(parseMerchantNotificationPage({...page,unread_count:0}).pending_dispatch_count).toBe(1)
})
it.each([
  { ...notice, notification_id: '70000000-0000-4000-8000-000000000001' },
  { ...notice, kind: 'order_created' }, { ...notice, phone: 'private' },
  { ...notice, occurred_at: 'invalid' }, { ...notice, read_at: true },
  { ...notice, order: { ...notice.order, shipping: orderFixture.shipping } },
  { ...notice, order: { ...notice.order, items: [] } },
  { ...notice, order: { ...notice.order, total_amount_minor: 1 } },
])('rejects wrong, unverified and private notification contracts %#', value => expect(() => parseMerchantNotification(value)).toThrow())
it.each([
  { ...page, unread_count: -1 }, { ...page, unread_count: '1' }, { ...page,pending_dispatch_count:-1 }, { ...page,pending_dispatch_count:'1' }, { ...page, items: [notice, notice] },
  { ...page, has_more: true }, { ...page, next_cursor: notice.notification_id },
])('rejects unsafe pages %#', value => expect(() => parseMerchantNotificationPage(value)).toThrow())
it('binds and encodes the queue bucket in a pagination cursor',async()=>{
  const rows=Array.from({length:20},(_,n)=>({...notice,notification_id:`10000000-0000-4000-8000-${String(n+1).padStart(12,'0')}`,order:{...notice.order,order_id:`10000000-0000-4000-8000-${String(n+1).padStart(12,'0')}`}}))
  const cursor=`0:${rows[19].notification_id}`
  expect(parseMerchantNotificationPage({...page,items:rows,has_more:true,next_cursor:cursor}).next_cursor).toBe(cursor)
  const request=vi.fn().mockImplementation(async(_path,parse)=>parse(page));await createMerchantNotificationApi({request}).list(cursor)
  expect(request.mock.calls[0][0]).toBe(`/commerce/merchant/notifications?cursor=${encodeURIComponent(cursor)}`)
  expect(()=>parseMerchantNotificationPage({...page,items:rows,has_more:true,next_cursor:`1:${rows[19].notification_id}`})).toThrow()
})
it('uses protected same-origin read commands and binds the response to its target', async () => {
  const request = vi.fn().mockImplementation(async (_path, parse) => parse({ ...notice, read_at: notice.occurred_at }))
  const api = createMerchantNotificationApi({ request })
  await api.read(notice.notification_id)
  expect(request.mock.calls[0][0]).toBe(`/commerce/merchant/notifications/${notice.notification_id}/read`)
  expect(request.mock.calls[0][3]).toBe('POST')
})
