import { act, render, screen, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { merchantSummary } from './fulfillmentFixtures'
import { orderFixture } from './purchasingFixtures'
import { notifyOrderChanged } from './orderChanges'

it('revalidates both merchant reminders and the open fulfillment queue on a cancellation hint, without reading addresses or writing', async () => {
  let cancelled = false
  const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } })
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), window.location.origin).pathname
    if (init?.method && init.method !== 'GET') throw new Error('Read-only synchronization must never write')
    const order = { ...merchantSummary, status: cancelled ? 'refund_pending' : 'paid', items: orderFixture.items.map(line => ({ ...line, images: [] })) }
    if (path === '/auth/session') return json({ authenticated: true, login_available: true, tenant_id: merchantSummary.order_id, customer_id: merchantSummary.order_id, subject: 'merchant-cancel-sync', csrf_token: 'c'.repeat(43), expires_at: new Date(Date.now() + 3600000).toISOString() })
    if (path === '/commerce/access') return json({ role: 'catalog_manager' })
    if (path === '/commerce/merchant/orders') return json({ items: [order], has_more: false, next_cursor: null })
    if (path === '/commerce/merchant/notifications') return json({ items: [{ notification_id: order.order_id, kind: 'order_paid', occurred_at: order.created_at, read_at: null, order }], unread_count: 1, pending_dispatch_count: cancelled ? 0 : 1, has_more: false, next_cursor: null })
    if (path === '/agent/sessions') return json({ sessions: [], has_more: false, next_cursor: null })
    return json({ items: [], has_more: false, next_cursor: null })
  })
  vi.stubGlobal('fetch', fetcher); vi.stubGlobal('BroadcastChannel', undefined)
  window.history.replaceState(null, '', '/app#fulfillment')
  try {
    const { CommerceApp } = await import('./CommerceApp')
    render(<CommerceApp />)
    await screen.findByRole('button', { name: '商家消息，1 笔待发货' })
    await screen.findByText('已付款 · 待发货', { exact: true })
    cancelled = true
    act(() => notifyOrderChanged(merchantSummary.order_id))
    await screen.findByRole('button', { name: '商家消息，无待发货' })
    await waitFor(() => expect(screen.queryByText('已付款 · 待发货', { exact: true })).not.toBeInTheDocument())
    expect(screen.getByText('退款处理中', { exact: true })).toBeVisible()
    const paths = fetcher.mock.calls.map(([input]) => new URL(String(input), window.location.origin).pathname)
    expect(paths.filter(path => path === '/commerce/merchant/orders').length).toBeGreaterThan(1)
    expect(paths.filter(path => path === '/commerce/merchant/notifications').length).toBeGreaterThan(1)
    expect(paths.some(path => path === `/commerce/merchant/orders/${merchantSummary.order_id}`)).toBe(false)
  } finally { window.history.replaceState(null, '', '/app'); vi.unstubAllGlobals() }
})
