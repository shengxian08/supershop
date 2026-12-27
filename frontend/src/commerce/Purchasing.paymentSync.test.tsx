import { act, render, renderHook, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { createCommerceApi } from './api'
import { createPurchasingApi } from './purchasingApi'
import type { PurchaseOrder } from './purchasingApi'
import { usePurchasing } from './Purchasing'
import { orderFixture } from './purchasingFixtures'
import { merchantSummary } from './fulfillmentFixtures'
import { ORDER_CHANGED_EVENT } from './orderChanges'

afterEach(() => vi.unstubAllGlobals())
function setup() {
  const api = { ...createPurchasingApi(createCommerceApi()), order: vi.fn().mockResolvedValue({ ...orderFixture, status: 'pending_payment' }), orders: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }) }
  const observed = vi.fn(), read = renderHook(() => usePurchasing(api))
  window.addEventListener(ORDER_CHANGED_EVENT, observed)
  return { api, ...read, observed, stop: () => window.removeEventListener(ORDER_CHANGED_EVENT, observed) }
}
it('announces only the fresh matching paid order once across checkout, legacy reads and referenced status polls', async () => {
  vi.stubGlobal('BroadcastChannel', undefined)
  const test = setup()
  try {
    await act(async () => { await test.result.current.readOrderDetails(orderFixture.order_id) })
    expect(test.observed).not.toHaveBeenCalled()
    test.api.order.mockResolvedValue({ ...orderFixture, status: 'paid' })
    await act(async () => { await test.result.current.readOrderDetails(orderFixture.order_id); await test.result.current.readOrderDetails(orderFixture.order_id); await test.result.current.readOrder(orderFixture.order_id) })
    expect(test.observed).toHaveBeenCalledOnce()
    expect((test.observed.mock.calls[0][0] as CustomEvent).detail).toEqual({ orderId: orderFixture.order_id })
    const another = { ...orderFixture, order_id: '10000000-0000-4000-8000-000000000088', status: 'processing' }
    test.api.orders.mockResolvedValue({ items: [another], has_more: false, next_cursor: null })
    await act(async () => { await test.result.current.refreshOrderStates([{ id: another.order_id }], new AbortController().signal) })
    expect(test.observed).toHaveBeenCalledTimes(2)
  } finally { test.stop() }
})
it.each(['cancelled', 'refund_pending', 'refunded', 'shipped', 'delivered'] as const)('never announces %s as a new pending-dispatch payment', async status => {
  const test = setup()
  try {
    test.api.order.mockResolvedValue({ ...orderFixture, status })
    await act(async () => { await test.result.current.readOrderDetails(orderFixture.order_id) })
    expect(test.observed).not.toHaveBeenCalled()
  } finally { test.stop() }
})
it('announces a first confirmed legacy payment read even if no pending snapshot was loaded', async () => {
  const test = setup()
  try {
    test.api.order.mockResolvedValue({ ...orderFixture, status: 'paid' })
    await act(async () => { await test.result.current.readOrder(orderFixture.order_id); await test.result.current.readOrder(orderFixture.order_id) })
    expect(test.observed).toHaveBeenCalledOnce()
  } finally { test.stop() }
})
it('never lets an older paid read broadcast over a newer cancelled order', async () => {
  const test = setup()
  try {
    let finish!: (value: PurchaseOrder) => void
    test.api.order.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const pending = test.result.current.readOrderDetails(orderFixture.order_id)
    await act(async () => {
      test.result.current.recordOrder({ ...orderFixture, status: 'cancelled' })
      finish({ ...orderFixture, status: 'paid' }); await pending
    })
    expect(test.observed).not.toHaveBeenCalled()
    expect(test.result.current.orderStatuses[orderFixture.order_id]).toBe('cancelled')
  } finally { test.stop() }
})
it('still announces a matching paid read when a newer history snapshot already observed the same paid state', async () => {
  const test = setup(), paid = { ...orderFixture, status: 'paid' as const }
  try {
    let finish!: (value: PurchaseOrder) => void
    test.api.order.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const reading = test.result.current.readOrderDetails(paid.order_id)
    await act(async () => { test.result.current.recordOrder(paid); finish(paid); await reading })
    expect(test.observed).toHaveBeenCalledOnce()
  } finally { test.stop() }
})
it('ignores payment acknowledgements, history loads, failed/wrong/aborted and unmounted reads', async () => {
  const test = setup(), paid = { ...orderFixture, status: 'paid' as const }
  try {
    await act(async () => { test.result.current.recordOrder(paid); test.api.orders.mockResolvedValue({ items: [paid], has_more: false, next_cursor: null }); await test.result.current.loadOrders() })
    expect(test.observed).not.toHaveBeenCalled()
    test.api.order.mockRejectedValueOnce(new Error('network'))
    await expect(test.result.current.readOrderDetails(paid.order_id)).rejects.toThrow()
    test.api.order.mockResolvedValueOnce({ ...paid, order_id: '10000000-0000-4000-8000-000000000099' })
    await expect(test.result.current.readOrderDetails(paid.order_id)).rejects.toThrow('Order identity mismatch')
    const control = new AbortController(); control.abort(); test.api.order.mockResolvedValue(paid)
    await test.result.current.readOrderDetails(paid.order_id, control.signal)
    let finish!: (value: PurchaseOrder) => void
    test.api.order.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const pending = test.result.current.readOrderDetails(paid.order_id)
    test.unmount(); finish(paid); await pending
    expect(test.observed).not.toHaveBeenCalled()
  } finally { test.stop() }
})
it.each([{ cancellation_requested: true }, { aftersale: { case_id: orderFixture.order_id, status: 'requested', version: 1, created_at: orderFixture.created_at } }])('does not announce a paid snapshot under cancellation or aftersale', async extra => {
  const test = setup()
  try {
    test.api.order.mockResolvedValue({ ...orderFixture, status: 'paid', ...extra })
    await act(async () => { await test.result.current.readOrderDetails(orderFixture.order_id) })
    expect(test.observed).not.toHaveBeenCalled()
  } finally { test.stop() }
})
it('updates the open merchant fulfillment queue and red badge after a fresh buyer payment read, with no manual refresh or address reads', async () => {
  vi.stubGlobal('BroadcastChannel', undefined)
  let paid = false
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method && init.method !== 'GET') throw new Error('Synchronization never writes')
    const order = { ...merchantSummary, status: 'paid', items: orderFixture.items.map(line => ({ ...line, images: [] })) }
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: merchantSummary.order_id, customer_id: merchantSummary.order_id, subject: 'merchant-payment-sync', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: 'catalog_manager' })
    if (path === '/commerce/merchant/orders') return json({ items: paid ? [order] : [], has_more: false, next_cursor: null })
    if (path === '/commerce/merchant/notifications') return json({ items: paid ? [{ notification_id: order.order_id, kind: 'order_paid', occurred_at: order.created_at, read_at: null, order }] : [], unread_count: paid ? 1 : 0, pending_dispatch_count: paid ? 1 : 0, has_more: false, next_cursor: null })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); window.history.replaceState(null, '', '/app#fulfillment')
  try {
    const { CommerceApp } = await import('./CommerceApp')
    render(<CommerceApp />)
    await screen.findByRole('button', { name: '商家消息，无待发货' })
    const buyer = setup()
    try {
      paid = true; buyer.api.order.mockResolvedValue({ ...orderFixture, order_id: merchantSummary.order_id, status: 'paid' })
      await act(async () => { await buyer.result.current.readOrderDetails(merchantSummary.order_id) })
      await screen.findByRole('button', { name: '商家消息，1 笔待发货' }, { timeout: 1000 })
      await screen.findByText('已付款 · 待发货', { exact: true })
      await waitFor(() => expect(screen.getByText(merchantSummary.order_no, { exact: true })).toBeVisible())
      const paths = fetcher.mock.calls.map(([input]) => new URL(String(input), window.location.origin).pathname)
      expect(paths.filter(path => path === '/commerce/merchant/orders').length).toBeGreaterThan(1)
      expect(paths.filter(path => path === '/commerce/merchant/notifications').length).toBeGreaterThan(1)
      expect(paths.some(path => path.startsWith('/commerce/merchant/orders/'))).toBe(false)
    } finally { buyer.stop(); buyer.unmount() }
  } finally { window.history.replaceState(null, '', '/app') }
})
