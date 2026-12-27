import { expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { createPaymentApi, parsePayment } from './paymentApi'
import { orderFixture } from './purchasingFixtures'

export const paymentFixture = { payment_id: '20000000-0000-4000-8000-000000000001', order_id: orderFixture.order_id,
  provider: 'wechatpay', state: 'open', amount_minor: 19800, currency: 'CNY', code_url: 'weixin://wxpay/bizpayurl/up?pr=synthetic123',
  cancel_requested: false, expires_at: orderFixture.expires_at, updated_at: orderFixture.created_at, failure_code: null }
it('rejects untrusted QR targets, unsafe amounts and arbitrary failure text', () => {
  expect(parsePayment(paymentFixture)).toMatchObject({ state: 'open' })
  for (const code_url of ['https://evil.example/pay', 'javascript:alert(1)', 'weixin://evil/bizpayurl?pr=1', 'weixin://wxpay/bizpayurl?pr=x#evil', 'weixin://wxpay/bizpayurl?pr=x\n']) {
    expect(() => parsePayment({ ...paymentFixture, code_url })).toThrow()
  }
  for (const patch of [{ amount_minor: 0 }, { amount_minor: 1.5 }, { currency: 'USD' }, { state: 'success' }, { failure_code: '<script>secret</script>' }]) expect(() => parsePayment({ ...paymentFixture, ...patch })).toThrow()
})
it('uses the bounded identity transport, CSRF, original UUID, and checks the response order', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(paymentFixture), { status: 202, headers: { 'Content-Type': 'application/json' } }))
  const api = createPaymentApi(createCommerceApi({ fetcher, csrf: 'c'.repeat(43) }))
  await api.start(orderFixture.order_id, paymentFixture.payment_id)
  expect(fetcher.mock.calls[0][1]).toMatchObject({ method: 'POST', credentials: 'same-origin', redirect: 'error', cache: 'no-store', headers: { 'X-CSRF-Token': 'c'.repeat(43) } })
  expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual({ client_request_id: paymentFixture.payment_id })
  const wrong = createPaymentApi(createCommerceApi({ fetcher: vi.fn().mockResolvedValue(new Response(JSON.stringify({ ...paymentFixture, order_id: paymentFixture.payment_id }), { headers: { 'Content-Type': 'application/json' } })) }))
  await expect(wrong.get(orderFixture.order_id)).rejects.toThrow()
})
