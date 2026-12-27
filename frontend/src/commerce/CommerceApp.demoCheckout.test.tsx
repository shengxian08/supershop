import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { cartFixture, orderFixture, shippingFixture } from './purchasingFixtures'

afterEach(() => { window.history.replaceState(null, '', '/app'); vi.unstubAllGlobals() })
function fixture(meta: unknown | null) {
  const writes: { path: string; body: unknown }[] = []
  let paid = false
  const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method === 'POST') writes.push({ path, body: JSON.parse(String(init.body)) })
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: orderFixture.order_id,
      customer_id: orderFixture.order_id, subject: 'synthetic-checkout-customer', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/demo/meta') return meta === null ? json({}, 503) : json(meta)
    if (path === '/commerce/access') return json({ role: null })
    if (path === '/commerce/cart') return json(cartFixture)
    if (path === '/commerce/checkout') return json(orderFixture)
    if (path === '/commerce/orders') return json({ items: writes.length ? [{ ...orderFixture, status: paid ? 'paid' : 'pending_payment' }] : [], has_more: false, next_cursor: null })
    if (path === `/commerce/orders/${orderFixture.order_id}/payment`) return json({ payment_id: '20000000-0000-4000-8000-000000000001', order_id: orderFixture.order_id,
      provider: 'wechatpay', state: 'processing', amount_minor: orderFixture.total_amount_minor, currency: 'CNY', code_url: null, cancel_requested: false,
      expires_at: orderFixture.expires_at, updated_at: orderFixture.created_at, failure_code: null })
    if (path === `/commerce/orders/${orderFixture.order_id}`) return json({ ...orderFixture, status: paid ? 'paid' : 'pending_payment' })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    if (path.startsWith('/health/')) return json({ status: 'ok' })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher)
  window.history.replaceState(null, '', '/demo/app#purchases')
  return { writes, pay: () => { paid = true } }
}

it('uses the server-advertised synthetic checkout mode in the real Demo workspace and submits no payment-code action', async () => {
  const state = fixture({ model_provider: 'deterministic', checkout_payment_mode: 'synthetic_auto' })
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  fireEvent.click(await screen.findByRole('button', { name: '去结算' }))
  const dialog = screen.getByRole('dialog', { name: '确认订单' })
  for (const [label, value] of [['收货人', shippingFixture.recipient], ['联系电话', shippingFixture.phone], ['省 / 州', shippingFixture.region], ['城市', shippingFixture.city], ['详细地址', shippingFixture.address_line]]) {
    fireEvent.change(within(dialog).getByLabelText(label), { target: { value } })
  }
  fireEvent.click(within(dialog).getByRole('checkbox', { name: /我已核对/ }))
  fireEvent.click(within(dialog).getByRole('button', { name: '确认提交订单' }))
  await within(dialog).findByRole('heading', { name: '正在模拟付款' })
  state.pay()
  await within(dialog).findByRole('heading', { name: '支付成功' }, { timeout: 2500 })
  expect(state.writes.map(write => write.path)).toEqual(['/commerce/checkout'])
  expect(state.writes[0].body).toMatchObject({ cart_version: cartFixture.version, quote_digest: cartFixture.quote_digest, shipping: shippingFixture })
  expect(within(dialog).queryByText(/微信|付款码|二维码/)).not.toBeInTheDocument()
  expect(window.location.hash).toBe('#purchases')
}, 10000)

it.each([null, { model_provider: 'deterministic' }, { checkout_payment_mode: 'manual' }])('keeps Demo checkout unavailable when automatic-payment metadata is absent or unverified (%j)', async meta => {
  const state = fixture(meta)
  const { CommerceApp } = await import('./CommerceApp')
  render(<CommerceApp />)
  await waitFor(() => expect(screen.getByRole('button', { name: '去结算' })).toBeDisabled())
  expect(await screen.findByText(/暂时无法确认演示支付配置/)).toBeVisible()
  expect(state.writes).toEqual([])
  expect(screen.queryByRole('dialog', { name: '确认订单' })).not.toBeInTheDocument()
})
